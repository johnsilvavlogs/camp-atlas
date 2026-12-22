import assert from "node:assert/strict";
import test from "node:test";
import {chooseLayer, clusterSavedMarkers, detailWindow, memberMapArea, memberRegion, PartyMap} from "./web/map.js";

const bounds = {minX: -100, maxX: 100, minZ: -100, maxZ: 100};
const floors = [
  {id: "lower", name: "Lower floor", maxY: 10},
  {id: "upper", name: "Upper floor", minY: 10},
].map(floor => ({...floor, kind: "game-art", bounds, image: "floor.png", worldToPixel: [1, 0, 0, 0, 1, 0]}));

function setup(t, {reducedMotion = false, layers = floors, regions = {test: {layers}}, imageClass, onSelect = () => {}} = {}) {
  let now = 0;
  const pending = [];
  const rect = {width: 800, height: 600, left: 0, top: 0};
  const noop = () => {};
  const nodes = [];
  const segments = [];
  const imageDraws = [];
  const fogReveals = [];
  let geometryReads = 0;
  let canvasReads = 0;
  let resizeObserver;
  let cursor;
  class Element extends EventTarget {
    constructor() {
      super();
      nodes.push(this);
      this.children = [];
      this.dataset = {};
      this.className = "";
      this.classList = {toggle: noop};
      this.style = {};
      this.attributes = {};
      this.setAttribute = (key, value) => { this.attributes[key] = value; };
      this.setPointerCapture = noop;
      this.writes = 0;
      const state = [];
      this.context = new Proxy({
        getTransform: () => ({a: 1, b: 0, c: 0, d: 1, e: 0, f: 0}),
        measureText: () => ({width: 50}),
        save: () => state.push([this.context.globalCompositeOperation, this.context.fillStyle]),
        restore: () => {
          const [operation, fillStyle] = state.pop() ?? [];
          this.context.globalCompositeOperation = operation;
          this.context.fillStyle = fillStyle;
        },
        clearRect: () => this.writes++,
        drawImage: image => { this.writes++; imageDraws.push(image.src); },
        createRadialGradient: (x, y, _r, _x2, _y2, radius) => {
          const stops = [];
          return {x, y, radius, stops, addColorStop: (...args) => stops.push(args)};
        },
        fillRect: () => {
          this.writes++;
          if (this.context.globalCompositeOperation === "destination-out") fogReveals.push(this.context.fillStyle);
        },
        beginPath: () => { cursor = null; },
        moveTo: (x, y) => { cursor = {x, y}; },
        lineTo: (x, y) => {
          if (cursor) segments.push([cursor, {x, y}]);
          cursor = {x, y};
        },
      }, {get: (target, key) => target[key] ?? noop});
    }

    getContext() { return this.context; }
    getBoundingClientRect() {
      if (this === canvas) canvasReads++;
      if (this.className === "motion-map-scale" || this.control) {
        geometryReads++;
        return this.controlRect ?? {width: 0, height: 0, left: 0, top: 0};
      }
      if (this.className === "motion-map-name") {
        geometryReads++;
        return {width: Math.min(parseFloat(this.style.maxWidth), 16 + this.textContent.length * 7), height: 23};
      }
      if (this.className === "motion-map-actor") {
        const world = this.parentElement.getBoundingClientRect();
        const [x, y] = translation(this);
        return {width: 0, height: 0, left: world.left + x, top: world.top + y};
      }
      if (this.className !== "motion-map-world") return rect;
      const [x, y] = this.style.transform ? translation(this) : [0, 0];
      return {width: 0, height: 0, left: rect.width / 2 + x, top: rect.height / 2 + y};
    }
    getClientRects() { return [rect]; }
    getAnimations() { return []; }
    append(...children) {
      for (const child of children) {
        child.remove?.();
        child.parentElement = this;
        this.children.push(child);
      }
    }
    appendChild(child) { this.append(child); return child; }
    before(sibling) {
      sibling.remove?.();
      sibling.parentElement = this.parentElement;
      const siblings = this.parentElement.children;
      siblings.splice(siblings.indexOf(this), 0, sibling);
    }
    replaceChildren(...children) {
      for (const child of [...this.children]) child.remove?.();
      this.append(...children);
    }
    remove() {
      if (!this.parentElement) return;
      const siblings = this.parentElement.children;
      siblings.splice(siblings.indexOf(this), 1);
      this.parentElement = null;
    }
  }
  const parent = new Element();
  const canvas = parent.appendChild(new Element());
  const elements = new Map([["map", canvas]]);
  const element = key => {
    const id = key.replace(/^#/, "");
    if (!elements.has(id)) {
      const node = new Element();
      node.control = /^[.#]/.test(key);
      elements.set(id, node);
    }
    return elements.get(id);
  };
  const document = Object.assign(new EventTarget(), {
    hidden: false, visibilityState: "visible", getElementById: element, querySelector: element, createElement: () => new Element(),
  });
  const motionPreference = Object.assign(new EventTarget(), {matches: reducedMotion});
  for (const [key, value] of Object.entries({
    document,
    window: Object.assign(new EventTarget(), {devicePixelRatio: 1, matchMedia: () => motionPreference}),
    performance: {now: () => now},
    requestAnimationFrame: callback => pending.push(callback),
    ResizeObserver: class {
      constructor(callback) { resizeObserver = callback; }
      observe() {}
      unobserve() {}
    },
    Option: Element,
    Image: imageClass ?? class { complete = true; naturalWidth = 256; naturalHeight = 256; },
  })) {
    const prior = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, {configurable: true, writable: true, value});
    t.after(() => prior ? Object.defineProperty(globalThis, key, prior) : delete globalThis[key]);
  }

  const map = new PartyMap({regions}, onSelect);
  function motionNode(className, id) {
    const node = nodes.find(node => node.parentElement && node.className.split(" ").includes(className) &&
      (id === undefined || node.dataset.id === id));
    assert.ok(node, `${className} should be rendered`);
    return node;
  }
  return {
    map,
    frame(time, frame, focus, {source = "live", campaign, savedSequence} = {}) {
      now = time;
      map.update(frame, focus, source, false, campaign, savedSequence);
    },
    report(time, sequence, x, {z = x / 2, y = 0, sessionId = "session", source = "live", campaign, savedSequence} = {}) {
      now = time;
      const focus = {id: "leader", name: "Leader", x, z, y};
      map.update({sequence, sessionId, region: "test", party: [focus]}, focus, source, false, campaign, savedSequence);
    },
    tick(time) {
      now = time;
      const callbacks = pending.splice(0);
      for (const callback of callbacks) callback(now);
      return callbacks.length;
    },
    setControl(selector, left, top, width, height, notify = true) {
      const node = element(selector);
      node.controlRect = {left, top, width, height, right: left + width, bottom: top + height};
      if (notify) resizeObserver([{target: node}]);
    },
    resize(width, height) {
      Object.assign(rect, {width, height});
      resizeObserver([{target: canvas}]);
    },
    geometryReads: () => geometryReads,
    canvasReads: () => canvasReads,
    input(type, fields) { canvas.dispatchEvent(Object.assign(new Event(type, {cancelable: true}), fields)); },
    setVisible(visible) {
      document.hidden = !visible;
      document.visibilityState = visible ? "visible" : "hidden";
      document.dispatchEvent(new Event("visibilitychange"));
    },
    segments,
    imageDraws,
    fogReveals,
    actor: () => motionNode("motion-map-actor", "leader"),
    actors: () => [...map.pane.actors.keys()],
    world: () => motionNode("motion-map-world"),
    pins: () => motionNode("motion-map-pins").children,
    note: () => element("map-note").textContent,
    mapType: () => element("map-type").textContent,
    raster: () => motionNode("motion-map-raster"),
    fog: () => motionNode("motion-map-fog"),
    floor: () => map.active?.id,
    center: () => ({...map.center}),
  };
}

const origin = {x: 0, z: 0};
const target = {x: 8, z: 4};

function duration(node) {
  assert.match(node.style.transitionDuration, /^\d+(\.\d+)?ms$/);
  return Number.parseFloat(node.style.transitionDuration);
}

function translation(node) {
  return node.style.transform.slice("translate(".length, -1).split(",").map(Number.parseFloat);
}

test("a live report transitions the marker and Follow without redrawing the map between reports", t => {
  const map = setup(t);
  map.report(0, 1, origin.x);
  map.tick(0);
  const actor = map.actor();
  const world = map.world();
  const raster = map.raster();
  assert.ok(raster.writes > 0, "the static raster should contain the map");
  const actorStart = translation(actor);
  const worldStart = translation(world);
  map.report(450, 2, target.x);
  map.tick(466);
  const [dx, dz] = translation(actor).map((value, axis) => value - actorStart[axis]);
  const [cameraX, cameraZ] = translation(world).map((value, axis) => value - worldStart[axis]);
  assert.ok(dx > 0 && dz < 0, "the marker should move right and up");
  assert.ok(Math.abs(dx + cameraX) < 0.01 && Math.abs(dz + cameraZ) < 0.01,
    "Follow should move the world by the opposite amount");
  assert.ok(duration(actor) > 0, "the marker should transition to its next position");
  assert.ok(duration(world) > 0, "the Follow camera should transition to its next position");

  assert.equal(map.raster(), raster, "the movement should reuse the existing raster canvas");
  const draws = raster.writes;
  for (let time = 482; time < 900; time += 16) assert.equal(map.tick(time), 0);
  assert.equal(raster.writes, draws);

  const actorEnd = actor.style.transform;
  const worldEnd = world.style.transform;
  map.report(900, 3, target.x);
  assert.equal(map.tick(916), 0, "an unchanged position report must not schedule a map draw");
  assert.equal(actor.style.transform, actorEnd);
  assert.equal(world.style.transform, worldEnd);
  assert.equal(map.tick(932), 0);
});

test("unchanged samples preserve the first stride's cadence and fall back after interruptions", t=>{
  const harness=setup(t);
  const {map}=harness;
  harness.report(0,1,0);harness.tick(0);
  const raster=harness.raster(), writes=raster.writes;
  harness.tick(450);
  assert.equal(map.acceptHeartbeat(2),true);
  harness.tick(475);
  assert.equal(map.acceptHeartbeat(2),true);
  assert.equal(map.lastFrameTime,450);
  harness.report(530,3,1);harness.tick(546);
  assert.equal(duration(harness.actor()),80);
  assert.equal(raster.writes,writes);
  assert.equal(map.acceptHeartbeat(2),false);
  harness.tick(3000);
  assert.equal(map.acceptHeartbeat(4),false);
  map.suspend();
  assert.equal(map.acceptHeartbeat(4),false);
});

test("sub-frame jitter at the normal cadence keeps actor and camera timing together", t=>{
  const map=setup(t);
  const gaps=[0,250,248,253,400];
  let now=0;
  for(const [i,gap] of gaps.entries()){
    now+=gap;
    map.report(now,i+1,origin.x+i*.5);
    map.tick(now+8);
    if(i>=2){
      assert.equal(duration(map.actor()),i===4 ? 400 : 250);
      assert.equal(duration(map.world()),duration(map.actor()));
    }
  }
});

test("moving leaves no trail on the map", t => {
  const map = setup(t);
  map.report(0, 1, origin.x);
  map.tick(0);
  map.report(450, 2, target.x);
  map.tick(466);
  // Only a trail connecting these diagonal reports could add a diagonal line in this view.
  assert.ok(map.segments.every(([a, b]) => a.x === b.x || a.y === b.y));
});

for (const {name, x, floor = "lower", time = 540, options} of [
  {name: "a teleport over 20 m", x: 40},
  {name: "a physical floor change at unchanged horizontal coordinates", x: 8, floor: "upper", options: {y: 10}},
  {name: "a new game session", x: 14, options: {sessionId: "new"}},
  {name: "a saved checkpoint", x: 14, options: {source: "save"}},
  {name: "a long break in animation and reports", x: 14, time: 6500},
]) {
  test(`${name} immediately renders its new location`, t => {
    const map = setup(t);
    map.report(0, 1, origin.x);
    map.tick(0);
    map.report(450, 2, target.x);
    map.tick(466);
    map.report(time, 3, x, options);
    map.tick(time + 16);
    assert.deepEqual(map.center(), {x, z: x / 2});
    assert.equal(duration(map.actor()), 0);
    assert.equal(duration(map.world()), 0);
    assert.equal(map.floor(), floor);
  });
}

test("browser and system shortcuts on the map leave zoom and Follow intact", t => {
  const harness=setup(t);
  harness.report(0,1,0);
  harness.tick(0);
  const {map}=harness, scale=map.scale, center=harness.center();
  for(const fields of [{key:"+",ctrlKey:true},{key:"-",metaKey:true},{key:"ArrowLeft",altKey:true},
                       {key:"ArrowRight",isComposing:true}])harness.input("keydown",fields);
  assert.equal(map.scale,scale);
  assert.deepEqual(harness.center(),center);
  assert.equal(map.follow,true);
  harness.input("keydown",{key:"+"});
  assert.ok(map.scale>scale);
});

test("panning keeps the camera still while the marker transitions", t => {
  const map = setup(t);
  map.report(0, 1, origin.x);
  map.tick(0);
  map.input("keydown", {key: "ArrowLeft"});
  map.tick(16);
  const panned = map.center();
  const pannedTransform = map.world().style.transform;
  assert.ok(panned.x < origin.x);

  map.report(450, 2, target.x);
  map.tick(466);
  assert.deepEqual(map.center(), panned);
  assert.equal(map.world().style.transform, pannedTransform);
  assert.ok(duration(map.actor()) > 0);
});

test("a pan becoming a pinch keeps the pending camera and batches touch geometry with the draw", t => {
  const harness=setup(t);
  const {map}=harness;
  harness.report(0,1,0);harness.tick(0);
  const touch=(type,id,x,y)=>harness.input(type,{pointerId:id,pointerType:"touch",button:0,clientX:x,clientY:y});
  touch("pointerdown",1,100,200);
  touch("pointermove",1,120,200);
  const panned=harness.center();
  touch("pointerdown",2,240,200);
  assert.deepEqual(harness.center(),panned,"the second touch must not restore the previous painted camera");
  const originalWorldX=panned.x+(180-map.w/2)/map.scale;
  const before=harness.canvasReads();
  for(let i=1;i<=20;i++)touch("pointermove",2,240+i,200);
  assert.equal(harness.canvasReads(),before,"each input uses the latest laid-out viewport");
  assert.equal(harness.tick(16),1);
  assert.ok(Math.abs(map.center.x+(190-map.w/2)/map.scale-originalWorldX)<1e-9);
  assert.equal(map.follow,false);
  touch("pointerup",2,260,200);
  const released=harness.center();
  touch("pointermove",1,140,200);
  harness.tick(32);
  assert.ok(Math.abs(map.center.x-released.x+20/map.scale)<1e-9);
});

test("Follow reuses its backing store while keeping both interpolated camera endpoints covered", t=>{
  const harness=setup(t);
  const {map}=harness;
  window.devicePixelRatio=2;
  harness.report(0,1,0,{z:0});harness.tick(0);
  const raster=harness.raster(), width=raster.width, height=raster.height, writes=raster.writes;
  let previous=0;
  for(const [step,x] of [10,20.5,30.5,41].entries()){
    const time=450*(step+1);
    harness.report(time,step+2,x,{z:0});harness.tick(time+16);
    assert.ok(duration(harness.world())>0);
    const tile=map.pane.tile;
    for(const endpoint of [previous,x]){
      assert.ok(Math.abs(tile.center.x-endpoint)*map.scale+map.w/2<=tile.w/2-4);
    }
    assert.equal(raster.width,width);
    assert.equal(raster.height,height);
    previous=x;
  }
  assert.ok(raster.writes>writes,"the route must cross the painted extent");
});

test("resuming a hidden tab cancels transitions to the last report", t => {
  const map = setup(t);
  map.report(0, 1, origin.x);
  map.tick(0);
  map.report(450, 2, target.x);
  map.tick(466);
  assert.ok(duration(map.actor()) > 0);

  map.setVisible(false);
  map.setVisible(true);
  map.tick(6500);
  assert.deepEqual(map.center(), target);
  assert.equal(duration(map.actor()), 0);
  assert.equal(duration(map.world()), 0);
});

test("reduced motion respects the browser preference", t => {
  const map = setup(t, {reducedMotion: true});
  map.report(0, 1, origin.x);
  map.tick(0);
  const before = map.actor().style.transform;

  map.report(450, 2, target.x);
  map.tick(466);
  assert.notEqual(map.actor().style.transform, before);
  assert.equal(duration(map.actor()), 0);
  assert.equal(duration(map.world()), 0);
});

function detailLevel(mip, width, height) {
  const cols = Math.ceil(width / 512), rows = Math.ceil(height / 512);
  return {mip, width, height, cols, rows,
    tiles: Array.from({length: cols * rows}, (_, index) =>
      `native-detail-${mip}${index.toString(16).padStart(63, "0")}.webp`)};
}

const native = detailLevel(0, 10000, 6003);
const intermediate = detailLevel(1, 5000, 3002);
const detailedFloor = {
  ...floors[0], width: 2500, height: 1501,
  worldToPixel: [5, 0, 750, 0, -5, 550],
  detailTiles: {tileSize: 512, gutter: 1, levels: [native, intermediate]},
};
const detailView = {center: {x: -40, z: -60}, w: 400, h: 300, scale: 24};

test("map detail follows physical display density and falls back to the overview", () => {
  assert.equal(detailWindow(detailedFloor, {...detailView, scale: 4}, 1), null);
  assert.equal(detailWindow(detailedFloor, {...detailView, scale: 8}, 1).level, intermediate);
  assert.equal(detailWindow(detailedFloor, {...detailView, scale: 8}, 2).level, native);
  assert.equal(detailWindow(detailedFloor, detailView, 2).level, native, "beyond native density, use the best available level");
  const {detailTiles, ...overview} = detailedFloor;
  assert.equal(detailWindow(overview, detailView, 2), null);
  assert.equal(detailWindow({...overview, detailTiles: {...detailTiles, tileSize: 0}}, detailView, 2), null);
});

test("map detail selects only visible tiles on a signed, rotated, non-square raster", () => {
  const layer = {...detailedFloor, worldToPixel: [3, 4, 715, -4, 3, 562.5]};
  const view = {...detailView, w: 480, h: 240};
  assert.deepEqual(detailWindow(layer, view, 1), {
    level: native, ratioX: 4, ratioY: 6003 / 1501, col0: 2, col1: 3, row0: 3, row1: 4,
  });
});

test("map detail clips to partial edge tiles and skips off-map views", () => {
  const view = {...detailView, w: 240, h: 120};
  for (const [center, col, row] of [[{x: -150, z: 110}, 0, 0], [{x: 349, z: -189.95}, 19, 11]]) {
    const {col0, col1, row0, row1} = detailWindow(detailedFloor, {...view, center}, 1);
    assert.deepEqual([col0, col1, row0, row1], [col, col, row, row]);
  }
  assert.equal(detailWindow(detailedFloor, {...view, center: {x: -170, z: 110}}, 1), null);
});

async function checkDetailBatch(t, failDecode) {
  const requests = new Map();
  class DelayedImage {
    set src(url) {
      assert.ok(!requests.has(url), `a tile should only be requested once while visible: ${url}`);
      requests.set(url, this);
      this.url = url;
      this.complete = url === "/atlas/floor.png";
      this.naturalWidth = this.complete ? 2500 : 0;
      this.naturalHeight = this.complete ? 1501 : 0;
    }

    get src() { return this.url; }

    decode() {
      this.decoded = new Promise((resolve, reject) => {
        this.finishDecode = resolve;
        this.failDecode = reject;
      });
      return this.decoded;
    }

    load(fail = false) {
      this.complete = true;
      if (fail) {
        this.failDecode(new Error("fixture image could not decode"));
        return this.decoded.catch(() => {});
      }
      this.naturalWidth = 514;
      this.naturalHeight = 514;
      this.finishDecode();
      return this.decoded;
    }
  }
  const layer = {...detailedFloor, detailTiles: {...detailedFloor.detailTiles,
    levels: [native, {...intermediate, tiles: intermediate.tiles.with(12, null)}],
  }};
  const map = setup(t, {layers: [layer], imageClass: DelayedImage});
  map.report(0, 1, 0);
  assert.equal(map.tick(0), 1);
  assert.deepEqual(map.imageDraws, ["/atlas/floor.png"]);
  const stage=map.map.pane.tile;

  // The initial raster covers rows 1–2 and columns 1–3. Row 1, column 2 has no tile.
  const visible = new Set([11, 13, 21, 22, 23].map(index => `/atlas/${intermediate.tiles[index]}`));
  const pending = [...requests.entries()].filter(([, image]) => !image.complete);
  assert.equal(pending.length, 3, "only three tile decodes can run at once");
  assert.equal(map.tick(16), 0, "pending images do not keep an animation frame running");

  const [firstUrl, first] = pending[0];
  await first.load(failDecode);
  assert.equal(map.tick(24), 0, "the first tile does not redraw while the batch is loading");
  for (const image of requests.values()) if (!image.complete) await image.load();
  assert.deepEqual(new Set([...requests.keys()].filter(url => url !== "/atlas/floor.png")), visible);
  assert.equal(map.tick(32), 1);
  assert.equal(map.map.pane.tile,stage,"decoded tiles repaint the same covered raster stage");
  if (failDecode) {
    visible.delete(firstUrl);
    visible.add("/atlas/floor.png");
    assert.equal(map.imageDraws[1], "/atlas/floor.png", "the overview stays beneath the tiles after a decode failure");
  }
  assert.deepEqual(new Set(map.imageDraws.slice(1)), visible);
  const draws = map.imageDraws.length;
  assert.equal(map.tick(48), 0, "loading detail schedules a single refresh");
  assert.equal(map.imageDraws.length, draws);
}

test("the overview draws immediately and a batch of visible detail tiles replaces it once",
  t => checkDetailBatch(t, false));

test("a failed detail tile keeps the overview available without a retry loop", t => checkDetailBatch(t, true));

function setupViewportCrops(t) {
  const base=detailLevel(2,2500,1501);
  const layer={...detailedFloor,detailTiles:{...detailedFloor.detailTiles,levels:[native,intermediate,base]}};
  const requested=new Map(), sizes=new Map();
  for(const level of layer.detailTiles.levels)for(const [index,name] of level.tiles.entries()){
    sizes.set(`/atlas/${name}`,[Math.min(512,level.width-(index%level.cols)*512)+2,
      Math.min(512,level.height-Math.floor(index/level.cols)*512)+2]);
  }
  class CropImage {
    set src(url) {
      requested.set(url,this);
      this.url=url;
      this.complete=url==="/atlas/floor.png";
      [this.naturalWidth,this.naturalHeight]=this.complete ? [layer.width,layer.height] : [0,0];
    }

    get src() {return this.url;}

    decode() {
      this.pending=new Promise((resolve,reject)=>{this.pass=resolve;this.fail=reject;});
      return this.pending;
    }

    async settle(ok=true) {
      this.complete=true;
      if(ok){[this.naturalWidth,this.naturalHeight]=sizes.get(this.url);this.pass();}
      else this.fail(new Error("crop could not decode"));
      await this.pending.catch(()=>{});
    }
  }
  const otherFloor={...layer,id:"other",detailTiles:null};
  const harness=setup(t,{regions:{test:{layers:[layer]},other:{layers:[otherFloor]}},imageClass:CropImage});
  const url=(level,index)=>`/atlas/${level.tiles[index]}`;
  return {harness,requested,layer,overview:[1,6].map(index=>url(base,index)),
    overviewOverscan:[0,5].map(index=>url(base,index)),fine:[12,13,22,23].map(index=>url(intermediate,index))};
}

test("visible overview crops paint before fine tiles and neither needs the full overview", async t=>{
  const {harness,requested,overview,overviewOverscan,fine}=setupViewportCrops(t);
  harness.report(0,1,0);
  assert.equal(harness.tick(0),1);
  assert.deepEqual([...requested.keys()],[...overview,fine[0]]);
  assert.equal(harness.map.pane.artLoading,true);
  assert.deepEqual(harness.imageDraws,[]);

  for(const name of overview)await requested.get(name).settle();
  assert.equal(harness.tick(16),1);
  assert.deepEqual(harness.imageDraws,overview);
  assert.equal(harness.map.pane.drawn,true);
  assert.ok([...requested.keys()].every(name=>!overviewOverscan.includes(name)),"overscan waits behind visible detail");
  for(const image of requested.values())if(!image.complete)await image.settle();
  assert.equal(harness.tick(32),1);
  assert.ok(fine.every(name=>harness.imageDraws.includes(name)));
  assert.ok(!requested.has("/atlas/floor.png"));
  assert.equal(harness.tick(48),0);
});

test("failed visible overview crops fall back to the original without waiting for the other crops", async t=>{
  const {harness,requested,overview}=setupViewportCrops(t);
  harness.report(0,1,0);
  harness.tick(0);
  await requested.get(overview[0]).settle(false);
  assert.equal(harness.tick(16),1);
  assert.equal(requested.get(overview[1]).complete,false);
  assert.deepEqual(harness.imageDraws,["/atlas/floor.png"]);
});

test("failed fine tiles retain exact overview crops without requesting the original", async t=>{
  const {harness,requested,overview,fine}=setupViewportCrops(t);
  harness.report(0,1,0);
  harness.tick(0);
  for(const image of requested.values())if(!image.complete)await image.settle(image.src!==fine[0]);
  harness.tick(16);
  assert.ok(overview.every(name=>harness.imageDraws.includes(name)));
  assert.ok(fine.slice(1).every(name=>harness.imageDraws.includes(name)));
  assert.ok(!harness.imageDraws.includes(fine[0]));
  assert.ok(!requested.has("/atlas/floor.png"));
  assert.equal(harness.tick(32),0);
});

test("low zoom uses exact overview crops until the view is broad enough for the original", t=>{
  const {harness,requested,layer}=setupViewportCrops(t);
  harness.report(0,1,0);
  harness.tick(0);
  harness.map.zoom(.56);
  harness.tick(16);
  const base=layer.detailTiles.levels.at(-1);
  const visible=harness.map.pane.detailFiles;
  assert.ok(visible.length && visible.every(name=>base.tiles.includes(name)));
  assert.ok(!requested.has("/atlas/floor.png"));

  harness.map.zoom(.1);
  harness.tick(32);
  assert.ok(requested.has("/atlas/floor.png"));
  assert.ok(harness.imageDraws.includes("/atlas/floor.png"));
});

test("floor changes release completed detail tiles and reuse in-flight tiles on a quick return", async t=>{
  const {harness,requested,overview}=setupViewportCrops(t);
  const {detailImages}=harness.map;
  harness.report(0,1,0);
  harness.tick(0);
  await requested.get(overview[0]).settle();
  const obsolete=requested.get(overview[1]);
  const reusable=[...requested.values()].find(image=>!image.complete && image!==obsolete);

  const focus={id:"leader",name:"Leader",x:0,z:0,y:0};
  harness.frame(16,{sequence:2,sessionId:"session",region:"other",party:[focus]},focus);
  harness.tick(16);
  assert.equal(detailImages.entries.size,3,"only the three in-flight decodes survive the floor change");
  await obsolete.settle();
  assert.equal(harness.tick(24),0,"an obsolete decode cannot repaint the new floor");
  assert.equal(detailImages.entries.size,2);

  harness.report(32,3,0);
  harness.tick(32);
  assert.equal(requested.get(reusable.src),reusable,"returning joins the earlier request for this tile");
  assert.equal(detailImages.inFlight,3,"obsolete and current work share the same concurrency limit");
  for(const image of requested.values())if(!image.complete)await image.settle();
  assert.equal(harness.tick(48),1);
  assert.ok(harness.imageDraws.includes(reusable.src));
});

function deferredRasters() {
  const requests=[];
  class Raster {
    complete=false;
    naturalWidth=0;
    naturalHeight=0;

    set src(url) {this.url=url;requests.push(this);}
    get src() {return this.url;}
    settle(width=0,height=width,callback=width ? this.onload : this.onerror) {
      this.complete=true;
      this.naturalWidth=width;
      this.naturalHeight=height;
      callback?.();
    }
  }
  return {requests,Raster};
}

test("full artwork survives same-floor zoom while recently visited floors share a pixel allowance", t=>{
  const {requests,Raster}=deferredRasters();
  const regions=Object.fromEntries([0,1,2,3,4,5].map(index=>[`area${index}`,{layers:[{
    ...detailedFloor,image:`area${index}.webp`,detailTiles:null,
  }]}]));
  const harness=setup(t,{regions,imageClass:Raster});
  const focus={id:"leader",name:"Leader",x:0,z:0,y:0};
  function visit(index,time,campaign="first") {
    harness.frame(time,{sequence:time,sessionId:"session",region:`area${index}`,party:[focus]},focus,{campaign});
    harness.tick(time);
  }
  visit(0,0);
  requests[0].settle(4096);
  harness.tick(1);
  harness.map.zoom(1.4);
  harness.tick(2);
  assert.equal(requests.length,1,"same-floor changes reuse the full overview");
  for(let index=1;index<=4;index++){
    visit(index,index*10);
    requests.at(-1).settle(1400);
    harness.tick(index*10+1);
  }
  assert.deepEqual([...harness.map.images.keys()],["/atlas/area2.webp","/atlas/area3.webp","/atlas/area4.webp"]);
  visit(3,50,"second");
  assert.equal(requests.length,5,"a recent small source can be reused across campaigns");
  visit(5,60);
  const previous=requests.at(-1);
  visit(3,70);
  previous.settle(4096);
  assert.equal(harness.tick(71),0,"an off-floor overview finishing cannot repaint the current floor");
  assert.equal(harness.map.images.has(previous.src),false);
});

test("a failed overview retries on a later redraw without restarting while in flight", t=>{
  const {requests,Raster}=deferredRasters();
  const harness=setup(t,{imageClass:Raster});
  harness.report(0,1,0);
  harness.tick(0);
  requests[0].settle();
  assert.equal(harness.tick(16),1);
  harness.map.zoom(1.4);
  harness.tick(32);
  assert.equal(requests.length,1);
  harness.tick(15001);
  harness.map.zoom(1.4);
  harness.tick(15002);
  harness.map.zoom(1.4);
  harness.tick(15003);
  assert.equal(requests.length,2);
  requests[1].settle(4096);
  assert.equal(harness.tick(15004),1);
  assert.equal(harness.imageDraws.at(-1),"/atlas/floor.png");
});

test("device-space detail compositing keeps integer clip edges and fractional gutters", () => {
  const clips=[], images=[], fallback=[];
  const context={save(){},restore(){},beginPath(){},clip(){},
    rect:(...args)=>clips.push(args),fillRect:(...args)=>fallback.push(args),
    drawImage:(_image,...args)=>images.push(args)};
  const matrix={a:1.75,b:0,c:0,d:1.25,e:-.4,f:.13};
  const cell={x:256,y:512,w:256,h:256,image:{}};
  PartyMap.prototype.drawDetailCell(context,matrix,cell,.5,.5,true,true);
  PartyMap.prototype.drawDetailCell(context,matrix,{...cell,x:512},.5,.5,true,true);
  assert.deepEqual(clips,[[448,640,448,320],[896,640,448,320]]);
  assert.deepEqual(fallback,clips);
  assert.deepEqual(images.map(rect=>rect.map(n=>Number(n.toFixed(3)))),
    [[446.725,639.505,449.75,321.25],[894.725,639.505,449.75,321.25]]);
});

// The saved Rivington marker catalog, with two synthetic overlaps added in the dense tests.
const rivington = [
  ["WYR_Circus_SUB", "location", "Circus of The Last Days", -57.854225, 42.474712, -54.341896],
  ["WYR_GurCamp_SUB", "location", "Gur Camp", 99.76138, 48.934402, -18.225182],
  ["WYR_MerchantsHouse_SUB", "location", "Arfur's Mansion", 28.828688, 50.305283, -77.68879],
  ["WYR_OpenHandTemple_SUB", "location", "Open Hand Temple", -34.5472, 44.299957, -4.759184],
  ["WYR_Posthouse_SUB", "location", "Sword Coast Couriers", 17.554146, 40.133953, 7.0214233],
  ["WYR_RaphaelTango_RaphaelRoom", "quest", "Raphael", -13.925764, 50.901283, 105.271164],
  ["WYR_RivingtonGeneral_SUB", "location", "The Rivington General", -0.1636982, 40.7362, -46.250324],
  ["WYR_South_SUB", "location", "South Span Checkpoint", 2.7481737, 37.53173, 38.830658],
].map(([id, type, label, x, y, z]) => ({id, type, label, x, y, z}));
const posthouse = rivington.find(pin => pin.id === "WYR_Posthouse_SUB");
const exactOverlap = {...posthouse, id: "quest-coincident", type: "quest", label: "Couriers quest"};
const nearOverlap = {...posthouse, id: "quest-nearby", type: "quest", label: "Nearby quest", x: posthouse.x+5};

test("clusters preserve the exact saved IDs across order changes, zoom and coincident coordinates", () => {
  const dense = [...rivington, exactOverlap, nearOverlap];
  const groups = clusterSavedMarkers(dense, 4);
  const clustered = groups.find(group => group.ids.includes(posthouse.id));
  assert.deepEqual(clustered.ids, [posthouse.id, exactOverlap.id, nearOverlap.id].sort());
  assert.deepEqual(clusterSavedMarkers(dense.toReversed(), 4), groups);

  const zoomed = clusterSavedMarkers(dense, 12, posthouse.id);
  assert.deepEqual(zoomed.find(group => group.anchor.id === posthouse.id), {
    anchor: posthouse, members: [posthouse, exactOverlap], ids: [posthouse.id, exactOverlap.id].sort(),
  });
  assert.ok(zoomed.some(group => group.anchor.id === nearOverlap.id && group.ids.length === 1));
});

const exterior = {...floors[0], id: "rivington", minY: 30, maxY: 120,
  bounds: {minX: -200, maxX: 200, minZ: -200, maxZ: 200}};
const cellar = {...exterior, id: "cellar", minY: 0, maxY: 30};
const saved = {campaign: "fixture", sessionId: "session", sequence: 824, region: "test", layerId: "rivington"};
const liveCheckpoint = {campaign: saved.campaign, savedSequence: saved.sequence, y: 40, z: 0};

function pinPosition(harness, node) {
  const world = harness.world().getBoundingClientRect();
  return {clientX: world.left + Number.parseFloat(node.style.left),
    clientY: world.top + Number.parseFloat(node.style.top)};
}

function tap(harness, point) {
  const fields = {pointerId: 1, pointerType: "touch", button: 0, ...point};
  harness.input("pointerdown", fields);
  harness.input("pointerup", fields);
}

test("drawn pins support hover, touch, category filtering and ordinary Follow without raster writes", t => {
  const selected = [];
  const harness = setup(t, {layers: [exterior, cellar], onSelect: id => selected.push(id)});
  const {map} = harness;
  map.onPinSelect = id => selected.push(id);
  map.setSavedOverlay({...saved, markers: rivington});
  harness.report(0, 1, 0, liveCheckpoint);
  harness.tick(0);
  const writes = harness.raster().writes;
  assert.equal(harness.pins().length, 0);

  map.setPinPreferences({locations: true});
  harness.tick(16);
  const node = harness.pins().find(pin => pin.attributes["aria-label"] === "Location: Sword Coast Couriers");
  assert.ok(node);
  const point = pinPosition(harness, node);
  harness.input("pointermove", {...point, pointerId: 9, pointerType: "mouse"});
  assert.equal(node.dataset.hovered, "true");
  assert.equal(node.children[1].hidden, false);
  assert.equal(node.children[1].textContent, posthouse.label);
  tap(harness, {...point, clientX: point.clientX + 18});
  tap(harness, {clientX: 400, clientY: 300});
  assert.deepEqual(selected, [posthouse.id, "leader"]);
  harness.input("pointerleave", {});
  assert.equal(node.dataset.hovered, undefined);

  harness.report(450, 2, 1, liveCheckpoint);
  assert.equal(harness.tick(466), 1);
  assert.ok(harness.pins().includes(node));
  assert.equal(harness.raster().writes, writes);
  assert.equal(harness.tick(482), 0);

  const from = pinPosition(harness, node);
  const drag = {pointerId: 1, pointerType: "touch", button: 0, ...from};
  harness.input("pointerdown", drag);
  harness.input("pointermove", {...drag, clientX: drag.clientX + 80});
  harness.input("pointerup", {...drag, clientX: drag.clientX + 80});
  harness.tick(498);
  assert.equal(map.follow, false);
  assert.ok(harness.center().x < 0);
  assert.deepEqual(selected, [posthouse.id, "leader"], "dragging from a pin pans without selecting it");
});

test("coincident pins open only their cluster and center the selected saved position exactly", t => {
  const activated = [];
  const harness = setup(t, {layers: [exterior, cellar]});
  const {map} = harness;
  map.onPinCluster = ids => activated.push(ids);
  const upstairs = {...posthouse, id: "fixture-other-floor", y: 10};
  const overlay = {...saved, markers: [...rivington, exactOverlap, upstairs]};
  map.setSavedOverlay(overlay);
  map.setPinPreferences({locations: true, quests: true});
  harness.report(0, 1, 0, liveCheckpoint);
  assert.equal(map.availableSavedOverlay(), overlay);
  assert.ok(!map.availableSavedMarkers().includes(upstairs));
  harness.tick(0);

  const cluster = harness.pins().find(pin => pin.dataset.kind === "cluster");
  assert.equal(cluster.children[0].textContent, "2");
  tap(harness, pinPosition(harness, cluster));
  assert.deepEqual(activated, [[posthouse.id, exactOverlap.id].sort()]);
  assert.equal(map.centerOnPin(upstairs), false);
  assert.equal(map.centerOnPin({...posthouse, x: 900}), true);
  harness.tick(16);
  assert.deepEqual(harness.center(), {x: posthouse.x, z: posthouse.z});
  assert.equal(map.follow, false);
  assert.equal(cluster.attributes["aria-pressed"], "true");
  assert.deepEqual(pinPosition(harness, cluster), {clientX: 400, clientY: 300});
  assert.equal(cluster.children[1].textContent, posthouse.label);

  map.manualLayer = "cellar";
  assert.equal(map.availableSavedOverlay(), null);
  map.manualLayer = null;
  harness.report(450, 2, 0, {...liveCheckpoint, savedSequence: saved.sequence + 1});
  assert.equal(map.availableSavedOverlay(), null);
  harness.tick(466);
  assert.equal(harness.pins().length, 0);
});

test("zoom progressively labels quests and locations while avoiding occupied label rectangles", t => {
  const harness = setup(t, {layers: [exterior]});
  const {map} = harness;
  const pins = [
    {...posthouse, id: "fixture-quest", type: "quest", x: 6, z: 10},
    {...posthouse, id: "fixture-location", x: 10.4, z: 10},
    {...posthouse, id: "fixture-next-location", x: 14.8, z: 10},
    {...posthouse, id: "fixture-isolated-quest", type: "quest", x: -34, z: 20},
  ];
  map.setSavedOverlay({...saved, markers: pins});
  map.setPinPreferences({quests: true, locations: true});
  harness.report(0, 1, 0, liveCheckpoint);
  harness.tick(0);
  map.zoom(.5);
  harness.tick(16);
  assert.deepEqual(harness.pins().filter(pin=>!pin.children[1].hidden).map(pin=>pin.dataset.kind), ["quest"]);

  map.zoom(2.5);
  harness.tick(32);
  const labels = harness.pins().flatMap(pin => {
    const label = pin.children[1];
    if (label.hidden) return [];
    return [{x: parseFloat(pin.style.left)+parseFloat(label.style.left),
      y: parseFloat(pin.style.top)+parseFloat(label.style.top), w: parseFloat(label.style.width), h: 22}];
  });
  assert.equal(labels.length, 4, "a sparse view shows two landmarks at about 11 pixels per metre");
  for (const [i, a] of labels.entries()) for (const b of labels.slice(i + 1)) {
    assert.ok(a.x+a.w<=b.x || b.x+b.w<=a.x || a.y+a.h<=b.y || b.y+b.h<=a.y);
  }
});

test("opening and closing an atlas panel relays available label space without repainting artwork", t => {
  const harness=setup(t,{layers:[exterior]});
  const {map}=harness;
  map.setSavedOverlay({...saved,markers:[{...posthouse,id:"quest",type:"quest",x:8,z:6}]});
  map.setPinPreferences({quests:true});
  harness.report(0,1,0,liveCheckpoint);
  harness.tick(0);
  const label=harness.pins()[0].children[1], raster=harness.raster(), writes=raster.writes;
  assert.equal(label.hidden,false);
  map.setObstruction({hidden:false,getBoundingClientRect:()=>({left:0,top:0,right:800,bottom:600,width:800,height:600})});
  harness.tick(16);
  assert.equal(label.hidden,true);
  map.setObstruction(null);
  harness.tick(32);
  assert.equal(label.hidden,false);
  assert.equal(raster.writes,writes);
});

test("marker labels avoid cached atlas controls through small live moves and a viewport resize", t => {
  const harness=setup(t,{layers:[exterior]});
  const {map}=harness;
  map.setSavedOverlay({...saved,markers:[{...posthouse,id:"quest",type:"quest",x:8,z:6}]});
  map.setPinPreferences({quests:true});
  harness.report(0,1,0,liveCheckpoint);
  harness.tick(0);
  const pin=harness.pins()[0], label=pin.children[1];
  const labelRect=()=>{
    assert.equal(label.hidden,false);
    const {clientX,clientY}=pinPosition(harness,pin);
    return {x:clientX-22+parseFloat(label.style.left),y:clientY-22+parseFloat(label.style.top),
      w:parseFloat(label.style.width),h:22};
  };
  const clears=({x,y,w,h},[left,top,width,height])=>x+w<=left || x>=left+width || y+h<=top || y>=top+height;
  const desktop=[408,190,132,42];
  assert.equal(clears(labelRect(),desktop),false,"fixture covers the existing automatic label position");
  harness.setControl(".atlas-readout",...desktop);
  harness.tick(16);
  assert.equal(clears(labelRect(),desktop),true);
  const reads=harness.geometryReads(), writes=harness.raster().writes;
  harness.report(450,2,3,liveCheckpoint);
  harness.tick(450);
  assert.equal(clears(labelRect(),desktop),true);
  assert.equal(harness.geometryReads(),reads,"live motion reuses overlay and nameplate measurements");
  assert.equal(harness.raster().writes,writes);

  const phone=[255,144,135,100];
  harness.setControl(".atlas-readout",...phone,false);
  harness.resize(390,420);
  harness.tick(466);
  assert.equal(clears(labelRect(),phone),true);
  assert.ok(harness.geometryReads()>reads,"a viewport resize measures new control geometry");
  assert.equal(harness.pins()[0],pin,"relayout preserves the hit target");
});

test("the focus nameplate clamps to an edge and moves out of floating controls independently of its marker", t => {
  const harness=setup(t,{layers:[exterior]});
  const options={campaign:saved.campaign,savedSequence:saved.sequence};
  const focus={id:"leader",name:"A very long character name for a narrow map",x:0,z:0,y:40};
  harness.resize(350,400);
  harness.frame(0,{sessionId:"session",sequence:1,region:"test",party:[focus]},focus,options);
  harness.tick(0);
  for(let move=0;move<3;move++){
    harness.input("keydown",{key:"ArrowRight"});
    harness.input("keydown",{key:"ArrowDown"});
  }
  harness.tick(16);
  const actor=harness.actor(), label=actor.children[0], marker=actor.getBoundingClientRect();
  assert.ok(Math.abs(marker.left-25)<1e-6 && Math.abs(marker.top-50)<1e-6);
  assert.equal(label.style.top,"-43px");
  assert.ok(Math.abs(marker.left+parseFloat(label.style.left)-4)<1e-6,"nameplate stays fully inside the map");

  harness.setControl(".atlas-readout",0,0,350,45,false);
  harness.map.invalidateObstructions();
  harness.tick(32);
  assert.deepEqual(actor.getBoundingClientRect(),marker,"the control does not shift the player's coordinate");
  assert.equal(label.style.top,"20px");
  assert.equal(label.style.visibility,"");
});

test("a dense view limits automatic names while still exposing selected and hovered locations", t => {
  const harness = setup(t, {layers: [exterior]});
  const {map} = harness;
  const pins=Array.from({length: 12},(_,index)=>({...posthouse,id:`fixture-dense-${index}`,
    label:`Marker ${index}`,type:index<4 ? "quest" : "location",x:-30+12*(index%6),z:10+9*Math.floor(index/6)}));
  map.setSavedOverlay({...saved, markers: pins});
  map.setPinPreferences({quests: true, locations: true});
  harness.report(0, 1, 0, liveCheckpoint);
  harness.tick(0);
  const labels = () => harness.pins().filter(pin=>!pin.children[1].hidden);
  assert.deepEqual(labels().map(pin=>pin.dataset.kind), ["quest", "quest"]);

  const location = harness.pins().find(pin=>pin.dataset.kind==="location");
  harness.input("pointermove", {...pinPosition(harness,location),pointerId: 9,pointerType: "mouse"});
  assert.ok(labels().includes(location));
  harness.input("pointerleave", {});
  assert.equal(location.children[1].hidden, true);

  const selected = pins.find(pin=>location.attributes["aria-label"] === `Location: ${pin.label}`);
  assert.equal(map.centerOnPin(selected), true);
  harness.tick(16);
  assert.ok(labels().includes(location));
  assert.equal(location.tabIndex, 0);
  assert.equal(location.children[1].attributes["aria-hidden"], "true");
  for(let node=location;node;node=node.parentElement)assert.equal(node.attributes["aria-hidden"], undefined);
});

test("fog reloads for a new checkpoint that uses the same endpoint and bounds", t => {
  const harness = setup(t, {layers: [exterior]});
  const {map} = harness;
  const fog = {url: "/api/saved-map-image?campaign=fixture", ...exterior.bounds};
  map.setSavedOverlay({...saved, markers: rivington, fog});
  map.setSavedOverlayVisibility({fog: true});
  harness.report(0, 1, 0, liveCheckpoint);
  harness.tick(0);
  assert.equal(harness.imageDraws.at(-1), fog.url);
  const draws = harness.imageDraws.length;

  map.setSavedOverlay({...saved, sequence: saved.sequence + 1, markers: rivington, fog: {...fog}});
  harness.report(450, 2, 0, {...liveCheckpoint, savedSequence: saved.sequence + 1});
  harness.tick(450);
  assert.equal(harness.imageDraws.length, draws + 1, "a fog checkpoint leaves the artwork raster intact");
  assert.equal(harness.imageDraws.at(-1), fog.url);
});

test("a late fog image from the previous checkpoint cannot repaint its replacement", t=>{
  const {requests,Raster}=deferredRasters();
  const harness=setup(t,{layers:[exterior],imageClass:Raster});
  const fog={url:"/api/saved-map-image?campaign=fixture",...exterior.bounds};
  harness.map.setSavedOverlay({...saved,fog});
  harness.map.setSavedOverlayVisibility({fog:true});
  harness.report(0,1,0,liveCheckpoint);
  harness.tick(0);
  requests[0].settle(4096);
  harness.tick(16);
  const previous=requests[1], previousCallback=previous.onload;
  assert.equal(previous.src,fog.url);
  harness.map.setSavedOverlay({...saved,sequence:saved.sequence+1,fog});
  harness.report(450,2,0,{...liveCheckpoint,savedSequence:saved.sequence+1});
  harness.tick(450);
  assert.equal(requests[2].src,fog.url);
  previous.settle(512,512,previousCallback);
  assert.equal(harness.tick(466),0);
  assert.equal(harness.imageDraws.includes(fog.url),false);
  requests[2].settle(512);
  assert.equal(harness.tick(482),1);
  assert.equal(harness.imageDraws.at(-1),fog.url);
});

function revealedGround(harness, from=0) {
  const {center,scale,w,h}=harness.map.pane.tile;
  return harness.fogReveals.slice(from).map(({x,y})=>[
    Math.round(center.x+(x-w/2)/scale)+0, Math.round(center.z-(y-h/2)/scale)+0,
  ]).sort((a,b)=>a[0]-b[0] || a[1]-b[1]);
}

test("saved fog reveals confirmed live party positions and preserves that ground without repainting artwork", t=>{
  const harness=setup(t,{layers:[exterior,cellar]});
  const {map}=harness;
  const actor={id:"leader",name:"Leader",region:saved.region,x:0,y:40,z:0};
  const ally={...actor,id:"ally",x:-8,z:6};
  const otherFloor={...actor,id:"below",x:8,y:3};
  const otherRegion={...actor,id:"elsewhere",region:"different-region",x:12};
  const frame={sessionId:saved.sessionId,sequence:1,party:[actor,ally,otherFloor,otherRegion]};
  const checkpoint={campaign:saved.campaign,savedSequence:saved.sequence};
  const fog={url:"/saved-fog.png",...exterior.bounds};
  map.setSavedOverlay({...saved,fog});
  map.setSavedOverlayVisibility({fog:true});
  harness.frame(0,frame,actor,checkpoint);
  harness.tick(0);
  const raster=harness.raster(), writes=raster.writes;
  const mask=harness.fog();
  const fogDraws=harness.imageDraws.filter(url=>url===fog.url).length;
  assert.equal(mask.style.display,"block");
  assert.equal(mask.style.left,raster.style.left);
  assert.equal(mask.style.top,raster.style.top);
  assert.deepEqual(revealedGround(harness),[[-8,6],[0,0]]);
  const [gradient]=harness.fogReveals;
  assert.equal(gradient.radius/map.scale,16);
  assert.deepEqual(gradient.stops,[[0,"#000"],[.72,"#000"],[1,"transparent"]]);

  const moved={...actor,x:6};
  harness.frame(250,{...frame,sequence:2,party:[moved,ally,otherFloor,otherRegion]},moved,checkpoint);
  assert.equal(harness.tick(250),1);
  assert.deepEqual(revealedGround(harness,2),[[6,0]]);
  assert.equal(raster.writes,writes);
  assert.equal(harness.imageDraws.filter(url=>url===fog.url).length,fogDraws);
  assert.equal(harness.tick(266),0);

  const replay=harness.fogReveals.length;
  map.setSavedOverlayVisibility({fog:false});
  harness.tick(282);
  assert.equal(mask.style.display,"none");
  assert.equal(raster.writes,writes);
  map.setSavedOverlayVisibility({fog:true});
  harness.tick(298);
  assert.deepEqual(revealedGround(harness,replay),[[-8,6],[0,0],[6,0]]);
  assert.equal(raster.writes,writes);

  const afterZoom=harness.fogReveals.length;
  map.zoom(1.4);
  harness.tick(314);
  assert.equal(mask.style.display,"block");
  assert.deepEqual(revealedGround(harness,afterZoom),[[-8,6],[0,0],[6,0]]);
});

test("saved and off-floor views omit live fog reveals while a new checkpoint discards old ground", t=>{
  const harness=setup(t,{layers:[exterior,cellar]});
  const {map}=harness;
  const actor={id:"leader",name:"Leader",region:saved.region,x:0,y:40,z:0};
  const upstairs={...actor,x:20};
  const downstairs={...actor,x:24,y:4};
  const frame={sessionId:saved.sessionId,sequence:saved.sequence,party:[actor]};
  const checkpoint={campaign:saved.campaign,savedSequence:saved.sequence};
  const fog={url:"/saved-fog.png",...exterior.bounds};
  map.setSavedOverlay({...saved,fog});
  map.setSavedOverlayVisibility({fog:true});
  harness.frame(0,frame,actor,checkpoint);
  harness.tick(0);
  assert.deepEqual(revealedGround(harness),[[0,0]]);

  harness.frame(250,{...frame,sequence:saved.sequence+1,party:[downstairs]},downstairs,checkpoint);
  harness.tick(250);
  assert.equal(harness.fog().style.display,"none");
  assert.equal(harness.fogReveals.length,1);

  harness.frame(500,{...frame,party:[upstairs]},upstairs,{...checkpoint,source:"save"});
  harness.tick(500);
  assert.equal(harness.fog().style.display,"block");
  assert.equal(harness.fogReveals.length,1);
  assert.match(harness.mapType(),/last saved exploration/);

  harness.frame(750,{...frame,sequence:saved.sequence+2,party:[upstairs]},upstairs,checkpoint);
  harness.tick(750);
  assert.deepEqual(revealedGround(harness,1),[[0,0],[20,0]]);

  const next={...saved, sequence:saved.sequence+1, fog:{...fog}};
  map.setSavedOverlay(next);
  harness.frame(1000,{...frame,sequence:saved.sequence+3,party:[upstairs]},upstairs,{...checkpoint,savedSequence:next.sequence});
  harness.tick(1000);
  assert.deepEqual(revealedGround(harness,3),[[20,0]]);
  assert.equal(map.fogReveal.count,1);
  assert.ok(map.fogReveal.used.length<=256*256);

  harness.frame(1250,{...frame,sequence:saved.sequence+4},actor,{...checkpoint,source:"offline"});
  harness.tick(1250);
  assert.equal(harness.fog().style.display,"none");
  assert.equal(harness.fogReveals.length,4);
});

test("a frame region only fills in its identified focus or proven single legacy row", () => {
  const leader={id:"leader",x:1,z:2};
  const follower={id:"follower",x:3,z:4};
  const frame={focusId:leader.id,region:"test",party:[leader,follower]};
  assert.equal(memberRegion(frame,leader),"test");
  assert.equal(memberRegion(frame,follower),"");
  assert.equal(memberRegion(frame,{...leader,region:null}),"");
  assert.equal(memberRegion(frame,{...follower,region:"camp"}),"camp");
  assert.equal(memberRegion({region:"test",party:[leader]},leader),"test");
  assert.equal(memberRegion({region:"test",party:[leader]},follower),"");
  assert.equal(memberRegion({region:"test",party:[leader,follower]},leader),"");
});

test("floor resolution checks the transformed image and requires height only for height-bounded floors", () => {
  const broad={...exterior,bounds,minY:undefined,maxY:undefined};
  const rotated={...cellar,width:10,height:10,worldToPixel:[1,1,0,1,-1,5],bounds:{minX:0,maxX:10,minZ:0,maxZ:10}};
  assert.equal(chooseLayer([broad,rotated],{x:4,z:2,y:8}),rotated);
  assert.equal(chooseLayer([broad,rotated],{x:8,z:8,y:8}),broad);
  assert.equal(chooseLayer([broad,rotated],{x:4,z:2}),null);
  assert.equal(chooseLayer([rotated],{x:4,z:2}),null);
  assert.equal(chooseLayer([broad],{x:4,z:2}),broad);
  assert.equal(chooseLayer([broad,rotated],{x:4,z:2,y:40}),broad);
});

const rivingtonArt={...exterior,id:"native-rivington",terrainId:"rivington",minY:undefined,maxY:undefined,
  bounds:{minX:-412.005282,maxX:358.504488,minZ:-364.80174,maxZ:497.89726}};
const bridgeArt={...exterior,id:"native-wyrms-crossing-under-bridge",terrainId:"wyrms-crossing-under-bridge",
  name:"Wyrm’s Crossing · Beneath the bridge",minY:-13.902,maxY:14.644967,
  bounds:{minX:-169.704725,maxX:80.042745,minZ:62.1073,maxZ:163.48598},
  footprint:[[65.317239,153.877285],[4.897759,163.485975],[-169.692901,141.405075],[-118.951461,73.029899],
    [-81.179695,65.285682],[-61.378383,71.8563305],[-49.050041,68.617279],[-43.81287,63.653537],
    [-33.862186,62.107303],[4.373112,68.518768],[29.766499,80.5519787],[80.030919,80.775421]]};
const rivingtonRegions={BGO_Main_A:{layers:[rivingtonArt,bridgeArt]}};
const arlen={id:"arlen",name:"Arlen",region:"BGO_Main_A",x:20,y:45,z:-75};
const kestrel={id:"kestrel",name:"Kestrel",region:"BGO_Main_A",x:28,y:2,z:97};
const astarion={id:"astarion",name:"Astarion",region:"BGO_Main_A",x:30,y:2,z:95};
const legacyTerrain={...rivingtonArt,id:"legacy-reconstruction",kind:"terrain",image:"legacy-terrain.webp",minY:30,maxY:60};

for(const floorKey of ["terrainId","floorId"]){
  test(`mixed catalogs use native artwork, floors, fog and pins with ${floorKey}`,t=>{
    const {terrainId,...artwork}=rivingtonArt;
    const native={...artwork,[floorKey]:terrainId,image:"native-rivington.webp"};
    const regions={BGO_Main_A:{layers:[legacyTerrain,native,bridgeArt]}};
    const harness=setup(t,{regions});
    const {map}=harness;
    const actor={...arlen,z:97};
    const frame={sessionId:"session",sequence:1,focusId:actor.id,region:actor.region,party:[actor]};
    const marker={id:"gate",type:"quest",label:"Gate",x:actor.x+2,y:actor.y,z:actor.z};
    const fog={url:"/fixture-fog.webp",...native.bounds};
    const overlay={...saved,region:actor.region,layerId:native.id,markers:[marker],fog};
    map.setSavedOverlay(overlay);
    map.setSavedOverlayVisibility({fog:true,pins:true});
    harness.frame(0,frame,actor,liveCheckpoint);
    harness.tick(0);

    assert.equal(harness.floor(),"rivington");
    assert.deepEqual(map.layers.map(layer=>layer.id),["rivington","wyrms-crossing-under-bridge"]);
    assert.deepEqual(harness.imageDraws,["/atlas/native-rivington.webp","/fixture-fog.webp"]);
    assert.deepEqual([...map.images.keys()],harness.imageDraws);
    assert.equal(map.availableSavedOverlay(),overlay);
    assert.deepEqual(map.availableSavedMarkers(),[marker]);
    assert.equal(harness.pins().length,1);

    map.layerMenu.value="wyrms-crossing-under-bridge";
    map.layerMenu.onchange();
    harness.tick(16);
    assert.equal(harness.floor(),"wyrms-crossing-under-bridge");
    assert.equal(map.availableSavedOverlay(),null);
    map.recenter();
    harness.tick(32);
    assert.equal(harness.floor(),"rivington");
    assert.equal(map.availableSavedOverlay(),overlay);
  });
}

test("preparing a new area keeps player positions visible and refreshes even when stationary", t=>{
  const harness=setup(t,{regions:{}});
  const {map}=harness;
  const frame={sessionId:"session",sequence:1,focusId:arlen.id,region:arlen.region,party:[arlen]};
  map.manifest.preparingRegions=[arlen.region];
  harness.frame(0,frame,arlen,liveCheckpoint);
  harness.tick(0);
  assert.equal(harness.mapType(),"Preparing this area’s map…");
  assert.deepEqual(harness.actors(),[arlen.id]);
  map.manifest.preparingRegions=[];
  map.manifest.unavailableRegions=[arlen.region];
  harness.frame(250,frame,arlen,liveCheckpoint);
  harness.tick(250);
  assert.equal(harness.mapType(),"Map preparation failed · Showing positions");
  assert.deepEqual(harness.actors(),[arlen.id]);
  map.manifest.unavailableRegions=[];
  map.manifest.regions=rivingtonRegions;
  harness.frame(500,frame,arlen,liveCheckpoint);
  harness.tick(500);
  assert.equal(harness.floor(),"rivington");
  assert.deepEqual(harness.actors(),[arlen.id]);
});

test("a terrain-only legacy area keeps party tracking on the unavailable-artwork grid",t=>{
  const regions={BGO_Main_A:{layers:[legacyTerrain]}};
  const harness=setup(t,{regions});
  const {map}=harness;
  const frame={sessionId:"session",sequence:1,focusId:arlen.id,region:arlen.region,party:[arlen]};
  harness.frame(0,frame,arlen,liveCheckpoint);
  harness.tick(0);
  assert.equal(memberMapArea({regions},frame,arlen).layer,null);
  assert.equal(harness.floor(),undefined);
  assert.equal(harness.mapType(),"Position grid · BG3 artwork unavailable");
  assert.equal(harness.imageDraws.length,0);
  assert.equal(map.images.size,0);
  assert.ok(harness.segments.length>0);
  assert.deepEqual(harness.actors(),[arlen.id]);
});

test("a last-seen map only renders a verified final checkpoint and never live reveals", t => {
  const harness=setup(t,{regions:rivingtonRegions});
  const {map}=harness;
  const frame={sessionId:"session",sequence:1,focusId:arlen.id,region:arlen.region,party:[arlen]};
  const overlay={...saved,region:arlen.region,layerId:rivingtonArt.id,markers:rivington};
  const options={campaign:"fixture",source:"lastSeen",savedSequence:824};
  map.setSavedOverlay(overlay);
  map.setSavedOverlayVisibility({fog:true,pins:true});
  harness.frame(0,frame,arlen,options);
  harness.tick(0);
  assert.equal(map.availableSavedOverlay(),overlay);
  assert.equal(map.availableLiveWaypoints(),null);
  harness.frame(20,frame,arlen,{...options,savedSequence:null});
  harness.tick(20);
  assert.equal(map.availableSavedOverlay(),null);
  harness.frame(40,frame,arlen,{...options,savedSequence:825});
  harness.tick(40);
  assert.equal(map.availableSavedOverlay(),null);
});

test("same-region Rivington groups draw on their physical floors and a focus change discards manual framing", t => {
  const harness=setup(t,{regions:rivingtonRegions});
  const {map}=harness;
  const outside=[arlen,...[1,2,3].map(n=>({...arlen,id:`outside-${n}`,x:arlen.x+n}))];
  const under=[kestrel,astarion,...[1,2].map(n=>({...kestrel,id:`under-${n}`,z:kestrel.z+n}))];
  const uncertain={...kestrel,id:"unknown-height",y:null};
  const unframed={id:"unframed",x:kestrel.x,y:kestrel.y,z:kestrel.z};
  const frame={sessionId:"session",sequence:1,focusId:arlen.id,region:arlen.region,party:[...outside,...under,uncertain,unframed]};
  const options={campaign:"fixture",savedSequence:824};
  const {layer}=memberMapArea({regions:rivingtonRegions},frame,kestrel);
  assert.equal(layer?.name,"Wyrm’s Crossing · Beneath the bridge");
  assert.equal(memberMapArea({regions:rivingtonRegions},frame,uncertain).layer,null);

  const overlay={...saved,region:arlen.region,layerId:rivingtonArt.id,markers:rivington};
  const reported=[];
  map.onPartyViewChange=()=>reported.push([map.active?.id,map.visibleMembers().map(member=>member.id)]);
  map.setSavedOverlay(overlay);
  harness.frame(0,frame,arlen,options);
  harness.tick(0);
  assert.deepEqual(harness.actors(),outside.map(member=>member.id));
  assert.equal(map.availableSavedOverlay(),overlay);

  harness.frame(20,frame,kestrel,options);
  harness.tick(20);
  assert.deepEqual(harness.actors(),under.map(member=>member.id));
  assert.deepEqual(harness.center(),{x:kestrel.x,z:kestrel.z});
  assert.equal(map.availableSavedOverlay(),null);

  map.layerMenu.value="rivington";
  map.layerMenu.onchange();
  harness.tick(40);
  assert.equal(harness.floor(),"rivington");
  assert.deepEqual(map.visibleMembers().map(member=>member.id),outside.map(member=>member.id));
  assert.match(harness.note(),/another floor/);
  assert.equal(map.availableSavedOverlay(),null);
  harness.input("keydown",{key:"ArrowLeft"});
  harness.tick(56);
  assert.equal(map.follow,false);
  map.recenter();
  harness.tick(58);
  assert.equal(harness.floor(),"wyrms-crossing-under-bridge");
  assert.deepEqual(harness.actors(),under.map(member=>member.id));
  assert.equal(map.manualLayer,null);
  map.layerMenu.value="rivington";
  map.layerMenu.onchange();

  harness.frame(60,frame,arlen,options);
  harness.tick(60);
  assert.equal(map.manualLayer,null);
  assert.equal(map.follow,true);
  assert.equal(duration(harness.world()),0);
  assert.deepEqual(harness.center(),{x:arlen.x,z:arlen.z});
  assert.deepEqual(reported.at(-1),["rivington",outside.map(member=>member.id)]);

  harness.frame(80,frame,uncertain,options);
  harness.tick(80);
  assert.equal(harness.floor(),undefined);
  assert.deepEqual(harness.actors(),[]);
  assert.match(harness.note(),/floor is uncertain/);
  assert.equal(map.availableSavedOverlay(),null);
});

test("an unmapped area draws a grid only with known coordinates and keeps unknown or unrelated actors out", t => {
  const mapAreas=rivingtonRegions;
  const harness=setup(t,{regions:mapAreas});
  const tracked={id:"tracked",region:"unmapped",x:8,y:1,z:-4};
  const peer={...tracked,id:"peer",x:12};
  const other={...tracked,id:"other",region:"elsewhere"};
  const unknown={...tracked,id:"unknown",region:null};
  const frame={focusId:tracked.id,sessionId:"test",sequence:1,region:"unmapped",party:[tracked,peer,other,unknown]};
  harness.frame(0,frame,tracked);
  harness.tick(0);
  assert.deepEqual(harness.actors(),[tracked.id,peer.id]);
  assert.deepEqual(harness.center(),{x:tracked.x,z:tracked.z});
  assert.equal(harness.imageDraws.length,0);

  harness.frame(20,frame,unknown);
  harness.tick(20);
  assert.deepEqual(harness.actors(),[]);
  assert.deepEqual(harness.center(),{x:0,z:0});
  assert.match(harness.note(),/No area recorded/);

  const missing={id:"missing",region:"unmapped"};
  harness.frame(40,{...frame,party:[missing,...frame.party]},missing);
  harness.tick(40);
  assert.deepEqual(harness.actors(),[]);
  assert.match(harness.note(),/No position recorded/);

  const recovered={...missing,x:-2,y:3,z:9};
  harness.frame(60,{...frame,sequence:2,party:[recovered,...frame.party]},recovered);
  harness.tick(60);
  assert.deepEqual(harness.center(),{x:recovered.x,z:recovered.z});
  assert.equal(duration(harness.world()),0);
  assert.ok(harness.actors().includes(recovered.id));
});

test("saved marker grants take effect on a same-floor focus change and invalidate stale hit targets", t => {
  const harness=setup(t,{layers:[exterior]});
  const {map}=harness;
  const viewer={id:"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",name:"Arlen",region:saved.region,x:0,y:40,z:0};
  const other={...viewer,id:"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",name:"Kestrel",x:2};
  const sharedQuest={...exactOverlap,label:"Shared quest",x:-18};
  const sharedLocation={...posthouse,id:"fixture-public",label:"Shared location",x:7,z:-14};
  const grant={...posthouse,visibleTo:[viewer.id]};
  const malformed=[[],null,viewer.id,[viewer.id,false],[viewer.id,"invalid"],""].map((visibleTo,index)=>
    ({...posthouse,id:`fixture-unavailable-${index}`,visibleTo}));
  const frame={sessionId:saved.sessionId,sequence:1,focusId:viewer.id,region:saved.region,party:[viewer,other]};
  const checkpoint={campaign:saved.campaign,savedSequence:saved.sequence};
  map.setSavedOverlay({...saved,markers:[sharedQuest,grant,sharedLocation,...malformed]});
  map.setPinPreferences({quests:true,locations:true,selectedId:grant.id});
  const selected=[];
  map.onPinSelect=id=>selected.push(id);
  harness.frame(0,frame,viewer,checkpoint);
  harness.tick(0);
  map.zoom(1.3);
  harness.tick(16);
  assert.deepEqual(map.availableSavedMarkers(),[sharedQuest,grant,sharedLocation]);
  const shared=harness.pins().find(node=>node.attributes["aria-label"]==="Quest: Shared quest");
  const privatePin=harness.pins().find(node=>node.attributes["aria-label"]===`Location: ${grant.label}`);
  assert.equal(privatePin.attributes["aria-pressed"],"true");
  const raster=harness.raster(), writes=raster.writes, scale=map.scale;
  const position=[shared.style.left,shared.style.top];

  harness.frame(20,frame,other,checkpoint);
  assert.deepEqual(map.availableSavedMarkers(),[sharedQuest,sharedLocation]);
  assert.equal(map.centerOnPin(grant),false);
  privatePin.onclick();
  tap(harness,pinPosition(harness,privatePin));
  assert.deepEqual(selected,[]);
  harness.tick(20);
  assert.equal(map.pinPreferences.selectedId,null);
  assert.ok(!harness.pins().includes(privatePin));
  assert.ok(harness.pins().includes(shared));
  assert.deepEqual([shared.style.left,shared.style.top],position);
  assert.equal(harness.raster(),raster);
  assert.equal(raster.writes,writes);
  assert.equal(map.scale,scale);
  tap(harness,pinPosition(harness,shared));
  assert.deepEqual(selected,[sharedQuest.id]);

  harness.frame(36,frame,viewer,checkpoint);
  harness.tick(36);
  assert.deepEqual(map.availableSavedMarkers(),[sharedQuest,grant,sharedLocation]);
  const restored=harness.pins().find(node=>node.attributes["aria-label"]===`Location: ${grant.label}`);
  assert.equal(restored.attributes["aria-pressed"],"false");
});

const waypointViewer={id:"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",name:"Roan",region:saved.region,x:0,y:40,z:0};
const waypointOther={...waypointViewer,id:"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",name:"Kestrel",x:2};
const liveWaypoint={id:"WAYP_WYR_Rivington",label:"Rivington",region:saved.region,x:12,y:44,z:9,
  visibleTo:[waypointViewer.id]};

test("live waypoints render without a saved overlay and stable samples reuse their pins", t=>{
  const harness=setup(t,{layers:[exterior,cellar]});
  const {map}=harness;
  const otherFloor={...liveWaypoint,id:"WAYP_lower",y:20};
  const otherRegion={...liveWaypoint,id:"WAYP_elsewhere",region:"elsewhere"};
  const otherViewer={...liveWaypoint,id:"WAYP_private",visibleTo:[waypointOther.id]};
  const malformed={...liveWaypoint,id:"WAYP_bad",visibleTo:[waypointViewer.id,"invalid"]};
  const unavailable={...liveWaypoint,id:"WAYP_unknown_height",y:undefined};
  const frame={sessionId:saved.sessionId,sequence:1,party:[waypointViewer,waypointOther],
    waypoints:[liveWaypoint,otherFloor,otherRegion,otherViewer,malformed,unavailable]};
  const activated=[];
  map.onPinSelect=id=>activated.push(id);
  map.setPinPreferences({waypoints:true});
  harness.frame(0,frame,waypointViewer);
  harness.tick(0);
  assert.equal(map.availableSavedOverlay(),null);
  const rows=map.availableSavedMarkers();
  assert.equal(rows,map.availableLiveWaypoints());
  assert.deepEqual(rows,[{...liveWaypoint,type:"waypoint",live:true}]);
  assert.equal(harness.pins().length,1);
  const [node]=harness.pins();
  assert.equal(node.dataset.kind,"waypoint");
  assert.equal(node.attributes["aria-label"],"Waypoint: Rivington");
  assert.equal(node.children[1].textContent,liveWaypoint.label);
  const position=pinPosition(harness,node);
  tap(harness,position);
  assert.deepEqual(activated,[liveWaypoint.id]);

  const writes=harness.raster().writes;
  harness.frame(250,{...frame,sequence:2,waypoints:structuredClone(frame.waypoints)},waypointViewer);
  assert.equal(harness.tick(250),0);
  assert.equal(map.availableSavedMarkers(),rows);
  assert.equal(harness.pins()[0],node);
  assert.equal(harness.raster().writes,writes);

  map.setPinPreferences({waypoints:false});
  harness.tick(266);
  assert.equal(harness.pins().length,0);
  assert.equal(map.centerOnPin({...liveWaypoint,x:900}),true);
  harness.tick(282);
  assert.deepEqual(harness.center(),{x:liveWaypoint.x,z:liveWaypoint.z});
  assert.equal(map.pinPreferences.waypoints,true);
  assert.equal(harness.pins()[0].attributes["aria-pressed"],"true");

  map.manualLayer="cellar";
  assert.equal(map.availableLiveWaypoints(),null);
  assert.equal(map.centerOnPin(liveWaypoint),false);
  map.queue();
  harness.tick(298);
  assert.equal(harness.pins().length,0);
});

test("live waypoint coverage replaces the saved waypoints while preserving quest and location pins", t=>{
  const harness=setup(t,{layers:[exterior]});
  const {map}=harness;
  const {region,...waypoint}=liveWaypoint;
  const savedWaypoint={...waypoint,type:"waypoint",x:waypoint.x-16};
  const savedOnly={...savedWaypoint,id:"WAYP_saved_only",x:-28};
  const denied={...savedWaypoint,id:"WAYP_denied",visibleTo:[waypointOther.id]};
  const unverified={id:"WAYP_unverified",type:"waypoint",label:"Unverified",x:-28,y:40,z:9};
  const location={...posthouse,x:waypoint.x,z:waypoint.z};
  const quest={...exactOverlap,x:-12,z:-12};
  const frame={sessionId:saved.sessionId,sequence:saved.sequence,region,party:[waypointViewer,waypointOther]};
  const checkpoint={campaign:saved.campaign,savedSequence:saved.sequence};
  const clusters=[];
  map.onPinCluster=ids=>clusters.push(ids);
  map.setSavedOverlay({...saved,markers:[savedWaypoint,savedOnly,denied,unverified,location,quest]});
  map.setPinPreferences({waypoints:true,quests:true,locations:true});

  harness.frame(0,frame,waypointViewer,checkpoint);
  harness.tick(0);
  assert.equal(map.availableLiveWaypoints(),null);
  assert.deepEqual(map.availableSavedMarkers(),[savedWaypoint,savedOnly,location,quest]);

  harness.frame(250,{...frame,sequence:825,waypoints:[liveWaypoint]},waypointViewer,checkpoint);
  harness.tick(250);
  assert.deepEqual(map.availableSavedMarkers(),[location,quest,{...liveWaypoint,type:"waypoint",live:true}]);
  const cluster=harness.pins().find(node=>node.dataset.kind==="cluster");
  assert.equal(cluster.dataset.hasWaypoint,"true");
  tap(harness,pinPosition(harness,cluster));
  assert.deepEqual(clusters,[[liveWaypoint.id,location.id].sort()]);

  harness.frame(500,{...frame,sequence:826,waypoints:[]},waypointViewer,checkpoint);
  assert.deepEqual(map.availableLiveWaypoints(),[]);
  assert.deepEqual(map.availableSavedMarkers(),[location,quest]);
  assert.equal(map.centerOnPin(liveWaypoint),false);
  cluster.onclick();
  harness.tick(500);
  assert.equal(clusters.length,1,"a stale cluster cannot activate after live waypoints are removed");
  assert.deepEqual(harness.pins().map(node=>node.dataset.kind).sort(),["location","quest"]);

  harness.frame(750,{...frame,waypoints:[liveWaypoint]},waypointViewer,{...checkpoint,source:"save"});
  harness.tick(750);
  assert.equal(map.availableLiveWaypoints(),null);
  assert.deepEqual(map.availableSavedMarkers(),[savedWaypoint,savedOnly,location,quest]);
  harness.frame(1000,{...frame,waypoints:[liveWaypoint]},waypointViewer,{...checkpoint,source:"offline"});
  harness.tick(1000);
  assert.equal(map.availableLiveWaypoints(),null);
  assert.deepEqual(map.availableSavedMarkers(),[]);
  assert.equal(harness.pins().length,0);
});

test("waypoints use confirmed ownership for the focused minion only", t=>{
  const harness=setup(t,{layers:[exterior]});
  const {map}=harness;
  const follower={...waypointViewer,id:"cccccccc-cccc-cccc-cccc-cccccccccccc",ownerId:waypointViewer.id,name:"Familiar"};
  const privateWaypoint={...liveWaypoint,id:"WAYP_private",visibleTo:[waypointOther.id]};
  const frame={sessionId:saved.sessionId,sequence:saved.sequence,party:[waypointViewer,waypointOther,follower]};
  const waypoints=[liveWaypoint,privateWaypoint];
  const checkpoint={campaign:saved.campaign,savedSequence:saved.sequence};
  map.setSavedOverlay({...saved,markers:waypoints.map(row=>({...row,type:"waypoint"}))});
  map.setPinPreferences({waypoints:true});

  harness.frame(0,{...frame,waypoints},follower,checkpoint);
  harness.tick(0);
  assert.deepEqual(map.availableLiveWaypoints().map(row=>row.id),[liveWaypoint.id]);
  harness.frame(250,{...frame,sequence:825,waypoints},waypointOther,checkpoint);
  harness.tick(250);
  assert.deepEqual(map.availableLiveWaypoints().map(row=>row.id),[privateWaypoint.id]);
  harness.frame(500,frame,follower,{...checkpoint,source:"save"});
  harness.tick(500);
  assert.deepEqual(map.availableSavedMarkers().map(row=>row.id),[liveWaypoint.id]);

  const stale={...frame,party:[waypointOther,follower]};
  harness.frame(750,stale,follower,{...checkpoint,source:"save"});
  harness.tick(750);
  assert.deepEqual(map.availableSavedMarkers(),[]);
  assert.equal(harness.pins().length,0);
});

test("the stacked Raphael quests can be inspected from beneath Wyrm’s Crossing", t=>{
  const upper={...rivingtonArt,name:"Rivington and Wyrm’s Crossing",image:"rivington.webp"};
  const lower={...bridgeArt,image:"bridge.webp"};
  const region=kestrel.region;
  const harness=setup(t,{regions:{[region]:{layers:[upper,lower]}}});
  const {map}=harness;
  const raphael={...rivington.find(row=>row.id==="WYR_RaphaelTango_RaphaelRoom"),journal:[
    {questId:"q1",objectiveId:"stage-1",title:"First quest",objective:"Speak with Raphael."},
    {questId:"q2",objectiveId:"stage-2",title:"Second quest",objective:"Meet Raphael."},
    {questId:"q3",objectiveId:"stage-3",title:"Third quest",objective:"Find Raphael."},
  ]};
  const upperLocation={...posthouse,x:raphael.x,z:raphael.z};
  const hiddenQuest={...raphael,id:"hidden-quest",visibility:"actors"};
  const wrongArtwork={...raphael,id:"wrong-artwork",y:kestrel.y};
  const fog={url:"/fixture-fog.webp",...upper.bounds};
  const overlay={...saved,region,layerId:upper.id,markers:[raphael,upperLocation,hiddenQuest,wrongArtwork],fog};
  const frame={sessionId:saved.sessionId,sequence:1,focusId:kestrel.id,region,party:[kestrel,arlen]};
  const checkpoint={campaign:saved.campaign,savedSequence:saved.sequence};
  map.setSavedOverlay(overlay);
  map.setSavedOverlayVisibility({fog:true,pins:true});
  harness.frame(0,frame,kestrel,checkpoint);
  harness.tick(0);
  assert.equal(harness.floor(),"wyrms-crossing-under-bridge");
  assert.equal(harness.note(),"Quest above · Raphael · 3 objectives");
  assert.deepEqual(harness.actors(),[kestrel.id]);
  assert.deepEqual(harness.pins(),[]);
  assert.equal(map.availableSavedOverlay(),null);
  const destinations=map.availableDestinations();
  assert.deepEqual(destinations,[{...raphael,otherFloor:upper.name}]);
  assert.equal(map.availableDestinations(),destinations);

  assert.equal(map.centerOnPin(upperLocation),false);
  assert.equal(map.centerOnPin({...destinations[0],x:9999}),true);
  harness.tick(16);
  assert.equal(harness.floor(),"rivington");
  assert.deepEqual(harness.center(),{x:raphael.x,z:raphael.z});
  assert.equal(map.follow,false);
  assert.equal(map.availableDestinations(),destinations);
  assert.equal(harness.note(),`Inspecting ${upper.name}. Use Follow to return to the party.`);
  assert.deepEqual(harness.imageDraws,["/atlas/bridge.webp","/atlas/rivington.webp"]);
  const [pin]=harness.pins();
  assert.equal(harness.pins().length,1);
  assert.equal(pin.attributes["aria-label"],"Quest: Raphael · 3 objectives");
  assert.equal(pin.children[1].textContent,"Raphael · 3 objectives");
  assert.deepEqual(pinPosition(harness,pin),{clientX:400,clientY:300});

  harness.frame(250,{...frame,sequence:2},kestrel,checkpoint);
  assert.equal(harness.tick(250),0);
  assert.equal(harness.pins()[0],pin);
  assert.equal(map.availableDestinations(),destinations);

  map.recenter();
  harness.tick(266);
  assert.equal(harness.floor(),"wyrms-crossing-under-bridge");
  assert.deepEqual(harness.center(),{x:kestrel.x,z:kestrel.z});
  assert.equal(map.inspection,null);
  assert.equal(map.follow,true);
  assert.deepEqual(harness.pins(),[]);

  assert.equal(map.centerOnPin(raphael),true);
  harness.tick(282);
  const selected=[];
  map.onPinSelect=id=>selected.push(id);
  const oldPin=harness.pins()[0];
  harness.frame(500,{...frame,sequence:3},kestrel,{...checkpoint,savedSequence:saved.sequence+1});
  assert.deepEqual(map.availableDestinations(),[]);
  oldPin.onclick();
  harness.tick(500);
  assert.deepEqual(selected,[]);
  assert.equal(harness.floor(),"wyrms-crossing-under-bridge");
  assert.equal(map.inspection,null);
});

test("other-floor waypoints require same-region live grants or a verified save", t=>{
  const farFloor={...cellar,bounds:{minX:40,maxX:130,minZ:40,maxZ:130}};
  const harness=setup(t,{layers:[exterior,farFloor]});
  const {map}=harness;
  const remote={...liveWaypoint,x:50,y:14,z:55};
  const savedWaypoint={...remote,type:"waypoint"};
  const liveRows=[remote,{...remote,id:"WAYP_other_region",region:"elsewhere"},
    {...remote,id:"WAYP_other_actor",visibleTo:[waypointOther.id]}];
  const frame={sessionId:saved.sessionId,sequence:saved.sequence,party:[waypointViewer,waypointOther]};
  const checkpoint={campaign:saved.campaign,savedSequence:saved.sequence};
  const overlay={...saved,layerId:farFloor.id,markers:[savedWaypoint]};
  map.setSavedOverlay(overlay);
  map.setPinPreferences({waypoints:true});

  harness.frame(0,{...frame,waypoints:liveRows},waypointViewer,checkpoint);
  harness.tick(0);
  const liveDestination={...remote,type:"waypoint",live:true,otherFloor:farFloor.name};
  assert.deepEqual(map.availableDestinations(),[liveDestination]);
  assert.equal(map.centerOnPin(remote),true);
  harness.tick(16);
  assert.equal(harness.floor(),farFloor.id);
  assert.deepEqual(harness.center(),{x:remote.x,z:remote.z});
  assert.equal(harness.pins()[0].attributes["aria-label"],"Waypoint: Rivington");

  harness.frame(250,{...frame,sequence:saved.sequence+1,waypoints:[]},waypointViewer,checkpoint);
  harness.tick(250);
  assert.equal(map.inspection,null);
  assert.equal(harness.floor(),exterior.id);
  assert.deepEqual(map.availableDestinations(),[]);

  harness.frame(500,frame,waypointViewer,{...checkpoint,source:"save"});
  harness.tick(500);
  assert.deepEqual(map.availableDestinations(),[{...savedWaypoint,otherFloor:farFloor.name}]);
  assert.equal(map.centerOnPin(remote),true);
  harness.tick(516);
  assert.equal(harness.floor(),farFloor.id);
  map.follow=true;
  harness.frame(750,frame,waypointViewer,{...checkpoint,source:"save"});
  harness.tick(750);
  assert.equal(map.inspection,null);
  assert.equal(harness.floor(),exterior.id);

  harness.frame(1000,{...frame,sessionId:"different-session"},waypointViewer,{...checkpoint,source:"save"});
  harness.tick(1000);
  assert.deepEqual(map.availableDestinations(),[]);
  assert.equal(map.centerOnPin(remote),false);
  harness.frame(1250,frame,waypointOther,{...checkpoint,source:"save"});
  harness.tick(1250);
  assert.deepEqual(map.availableDestinations(),[]);
  assert.equal(map.centerOnPin(remote),false);
});
