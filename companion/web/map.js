const finite = Number.isFinite;
const located = p => p && finite(p.x) && finite(p.z);
const inside = (p, b) => b && located(p) && p.x >= b.minX && p.x <= b.maxX && p.z >= b.minZ && p.z <= b.maxZ;
function withinFootprint(p, l) {
  if (!inside(p,l.bounds)) return false;
  const matrix=l.worldToPixel;
  if(l.width>0 && l.height>0 && matrix?.length===6){
    const [a,b,c,d,e,f]=matrix;
    const x=a*p.x+b*p.z+c, z=d*p.x+e*p.z+f;
    if(x< -1e-6 || x>l.width+1e-6 || z< -1e-6 || z>l.height+1e-6)return false;
  }
  const corners=l.footprint;
  if (!Array.isArray(corners) || corners.length<3) return true;
  let included=false;
  for (let i=0,j=corners.length-1; i<corners.length; j=i++) {
    const [xi,zi]=corners[i], [xj,zj]=corners[j];
    const dx=xj-xi, dz=zj-zi, px=p.x-xi, pz=p.z-zi;
    if(Math.abs(px*dz-pz*dx)<=1e-8*Math.max(1,Math.abs(dx),Math.abs(dz)) &&
       p.x>=Math.min(xi,xj) && p.x<=Math.max(xi,xj) && p.z>=Math.min(zi,zj) && p.z<=Math.max(zi,zj))return true;
    if ((zi>p.z)!==(zj>p.z) && p.x < (xj-xi)*(p.z-zi)/(zj-zi)+xi) included=!included;
  }
  return included;
}
const area = l => (l.bounds.maxX - l.bounds.minX) * (l.bounds.maxZ - l.bounds.minZ);
const inHeight = (p, l) => !(finite(l.minY) || finite(l.maxY)) ||
  (finite(p.y) && (!finite(l.minY) || p.y >= l.minY) && (!finite(l.maxY) || p.y < l.maxY));
const hasHeight = l => finite(l.minY) || finite(l.maxY);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const FIRST_STRIDE_MS = 180;
const MAX_STRIDE_MS = 500;
const STALE_MOTION_MS = 2000;
// BG3's Rivington art has both empty tiles and opaque borders of this colour.
// Match the authored matte so the boundaries of transparent tiles disappear.
const MAP_GROUND = "#0d1915";
const NO_DETAIL_TILES = Object.freeze([]);
const NATIVE_TILE_NAME = /^native-detail-[0-9a-f]{64}\.webp$/;
const MAX_OVERVIEW_CROPS = 12;
const IMAGE_RETRY_MS = 15000;
const RECENT_IMAGE_PIXELS = 4 * 1024 * 1024;
const RECENT_IMAGE_COUNT = 6;
const NO_MARKERS = Object.freeze([]);
const ACTOR_UUID = /^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i;
const MARKER_CATEGORIES = {quest:"quests", waypoint:"waypoints", location:"locations"};
const MARKER_LABELS = {quest:"Quest", waypoint:"Waypoint", location:"Location"};
const PIN_RADIUS = 22;
const PIN_LAYOUT_PAD = 64;
const PIN_LABEL_HEIGHT = 22;
const FOCUS_RADIUS = 15;
const FOG_REVEAL_RADIUS = 16;
const FOG_REVEAL_GRID = 256;
const MAP_CONTROLS = [".map-meta", ".map-tools", "#layer-control", ".map-footer", "#saved-map-controls",
  ".atlas-readout", ".atlas-window-tools", "#atlas-party-rail", ".atlas-actions", "#atlas-panel-close", "#map-marker-finder"];

// Smallest singular value of the world-to-image transform: source pixels per metre
// along its least-detailed direction. Works for rotated and non-square layers too.
function pixelDensity(a,b,d,e) {
  const longest=(Math.hypot(a+e,d-b)+Math.hypot(a-e,d+b))/2;
  return longest ? Math.abs(a*e-b*d)/longest : 0;
}

function validTileLayout(detail) {
  return detail && Array.isArray(detail.levels) && Number.isInteger(detail.tileSize) && detail.tileSize>0 &&
    Number.isInteger(detail.gutter) && detail.gutter>=0;
}

function validTileLevel(level,size) {
  return level && Number.isInteger(level.width) && level.width>0 && Number.isInteger(level.height) && level.height>0 &&
    level.cols===Math.ceil(level.width/size) && level.rows===Math.ceil(level.height/size) &&
    Array.isArray(level.tiles) && level.tiles.length===level.cols*level.rows;
}

function tileWindow(layer,view,level,size) {
  const [a,b,c,d,e,f]=layer.worldToPixel;
  const ratioX=level.width/layer.width, ratioY=level.height/layer.height;
  const cx=a*view.center.x+b*view.center.z+c, cy=d*view.center.x+e*view.center.z+f;
  const halfX=(Math.abs(a)*view.w+Math.abs(b)*view.h)/(2*view.scale);
  const halfY=(Math.abs(d)*view.w+Math.abs(e)*view.h)/(2*view.scale);
  const left=Math.max(0,(cx-halfX)*ratioX), right=Math.min(level.width,(cx+halfX)*ratioX);
  const top=Math.max(0,(cy-halfY)*ratioY), bottom=Math.min(level.height,(cy+halfY)*ratioY);
  if(!(right>left && bottom>top))return null;
  return {level,ratioX,ratioY,col0:Math.floor(left/size),col1:Math.ceil(right/size)-1,
    row0:Math.floor(top/size),row1:Math.ceil(bottom/size)-1};
}

export function detailWindow(layer,view,dpr=1) {
  const detail=layer?.detailTiles;
  if(layer?.kind!=="game-art" || !validTileLayout(detail) ||
     !Array.isArray(layer.worldToPixel) || layer.worldToPixel.length!==6 || !layer.worldToPixel.every(finite) ||
     !located(view?.center) || !(layer.width>0 && layer.height>0 && view.w>0 && view.h>0 && view.scale>0 && dpr>0))return null;
  const [a,b,,d,e]=layer.worldToPixel;
  const base=pixelDensity(a,b,d,e), demand=view.scale*dpr;
  if(!base || demand<=base)return null;
  // Take the coarsest level that satisfies the display, or the finest available.
  let level=null, chosenDensity=0;
  for(const candidate of detail.levels){
    if(!validTileLevel(candidate,detail.tileSize) || candidate.width<=layer.width || candidate.height<=layer.height)continue;
    const rx=candidate.width/layer.width, ry=candidate.height/layer.height;
    const density=pixelDensity(a*rx,b*rx,d*ry,e*ry);
    if(!level || (chosenDensity<demand ? density>chosenDensity : density>=demand && density<chosenDensity)){
      level=candidate;chosenDensity=density;
    }
  }
  return level ? tileWindow(layer,view,level,detail.tileSize) : null;
}

// Only the current raster's tiles are queued. Keep a small working set as the
// camera moves and coalesce a batch of completed decodes into one raster update.
class DetailImages {
  constructor(onReady) {
    this.entries=new Map();this.files=NO_DETAIL_TILES;this.wanted=new Set();this.pending=[];
    this.inFlight=0;this.onReady=onReady;
  }

  request(files,milestones=[],floor=this.floor,campaign=this.campaign) {
    const changedFloor=floor!==this.floor || campaign!==this.campaign;
    if(files===this.files && !changedFloor)return;
    this.floor=floor;this.campaign=campaign;
    this.files=files;this.wanted=new Set(files);this.pending=[];
    this.milestones=[...milestones,files.length];this.nextMilestone=0;this.settledThrough=0;
    this.firstArtwork=new Set(files.slice(0,milestones[0] || 0));
    for(const name of this.wanted){
      const entry=this.entries.get(name);
      if(entry && (entry.failedAt===undefined || performance.now()-entry.failedAt<IMAGE_RETRY_MS)){
        entry.discard=false;
        this.entries.delete(name);this.entries.set(name,entry);
      }else{
        this.entries.delete(name);this.pending.push(name);
      }
    }
    if(changedFloor){
      for(const [name,entry] of this.entries){
        if(this.wanted.has(name))continue;
        // Keep the concurrency slot until the decode settles. If the floor comes
        // back in the meantime, the new plan can reuse that request.
        if(entry.loading)entry.discard=true;
        else this.entries.delete(name);
      }
    }
    this.milestoneReached();
    this.trim();this.pump();
  }

  milestoneReached() {
    while(this.settledThrough<this.files.length){
      const entry=this.entries.get(this.files[this.settledThrough]);
      if(!entry || entry.loading)break;
      this.settledThrough++;
    }
    const before=this.nextMilestone;
    while(this.milestones[this.nextMilestone]<=this.settledThrough)this.nextMilestone++;
    return this.nextMilestone!==before;
  }

  trim() {
    // Hold a recently crossed strip so a short reversal can reuse decoded tiles.
    const limit=Math.max(24,this.wanted.size,Math.min(32,this.wanted.size+5));
    for(const [name,entry] of this.entries){
      if(this.entries.size<=limit)break;
      if(!entry.loading && !this.wanted.has(name))this.entries.delete(name);
    }
  }

  pump() {
    while(this.inFlight<3 && this.pending.length){
      const name=this.pending.shift(), img=new Image();
      const entry={loading:true,image:null};this.entries.set(name,entry);this.inFlight++;
      const finish=ok=>{
        entry.loading=false;
        if(entry.discard)this.entries.delete(name);
        else if(ok && img.naturalWidth)entry.image=img;
        else entry.failedAt=performance.now();
        this.inFlight--;this.pump();this.trim();
        if(this.wanted.has(name) && (this.milestoneReached() || (!entry.image && this.firstArtwork.has(name)))){
          this.onReady(this.files);
        }
      };
      img.decoding="async";
      if(typeof img.decode==="function"){
        img.src="/atlas/"+name;img.decode().then(()=>finish(true),()=>finish(img.complete && img.naturalWidth>0));
      }else{
        img.onload=()=>finish(true);img.onerror=()=>finish(false);img.src="/atlas/"+name;
      }
    }
  }
}

function mapElement(tag, className) {
  const node=document.createElement(tag);
  node.className=className;
  return node;
}

// Only transformations change between game reports. The browser interpolates them
// without running a JavaScript frame loop or redrawing the map underneath.
function moveLayer(layer, x, y, duration, snap=false) {
  const changed=layer.x!==x || layer.y!==y;
  if (!changed && !snap) return;
  const ms=snap || layer.x===undefined ? 0 : duration;
  if (layer.duration!==ms) layer.node.style.transitionDuration=ms+"ms";
  if (changed) layer.node.style.transform=`translate(${x}px, ${y}px)`;
  if (snap && layer.duration) {
    for (const motion of layer.node.getAnimations()) motion.cancel();
  }
  layer.x=x;layer.y=y;layer.duration=ms;
}

function project(p, view) {
  return {x:view.w/2+(p.x-view.center.x)*view.scale,y:view.h/2-(p.z-view.center.z)*view.scale};
}

function newFogReveal(key, bounds) {
  const width=bounds.maxX-bounds.minX, height=bounds.maxZ-bounds.minZ;
  if(!finite(width) || !finite(height) || width<=0 || height<=0)return null;
  const step=Math.max(4,width/FOG_REVEAL_GRID,height/FOG_REVEAL_GRID);
  const cols=Math.min(FOG_REVEAL_GRID,Math.ceil(width/step)), rows=Math.min(FOG_REVEAL_GRID,Math.ceil(height/step));
  return {key,bounds,step,cols,rows,used:new Uint8Array(cols*rows),points:new Float32Array(cols*rows*2),count:0};
}

function fogRevealCell(value, min, step, count) {
  return clamp(Math.floor((value-min)/step),0,count-1);
}

function stampFogReveal(ctx, view, reveal, index) {
  const point=project({x:reveal.points[index*2],z:reveal.points[index*2+1]},view);
  const radius=FOG_REVEAL_RADIUS*view.scale;
  if(point.x+radius<=0 || point.y+radius<=0 || point.x-radius>=view.w || point.y-radius>=view.h)return;
  const edge=ctx.createRadialGradient(point.x,point.y,0,point.x,point.y,radius);
  edge.addColorStop(0,"#000");edge.addColorStop(.72,"#000");edge.addColorStop(1,"transparent");
  ctx.fillStyle=edge;
  ctx.fillRect(point.x-radius,point.y-radius,radius*2,radius*2);
}

function drawFogReveals(ctx, view, reveal, additions) {
  ctx.save();ctx.globalCompositeOperation="destination-out";
  if(additions){
    for(const index of additions)stampFogReveal(ctx,view,reveal,index);
  }else{
    const {step,cols,rows,bounds}=reveal;
    const x=view.w/(2*view.scale)+FOG_REVEAL_RADIUS, z=view.h/(2*view.scale)+FOG_REVEAL_RADIUS;
    const left=fogRevealCell(view.center.x-x,bounds.minX,step,cols), right=fogRevealCell(view.center.x+x,bounds.minX,step,cols);
    const bottom=fogRevealCell(view.center.z-z,bounds.minZ,step,rows), top=fogRevealCell(view.center.z+z,bounds.minZ,step,rows);
    for(let row=bottom;row<=top;row++)for(let col=left;col<=right;col++){
      const index=row*cols+col;
      if(reveal.used[index])stampFogReveal(ctx,view,reveal,index);
    }
  }
  ctx.restore();
}

function rasterExtent(viewport, pad, travel) {
  // Both ends of a Follow transition share the usual overscan. Grow in steps
  // only when the camera would otherwise leave the painted area.
  const extra=Math.max(0,travel+8-2*pad);
  return Math.ceil(viewport+2*pad+Math.ceil(extra/32)*32);
}

const markerPriority=type=>type==="quest" ? 0 : type==="waypoint" ? 1 : 2;

export function clusterSavedMarkers(markers, scale, selectedId) {
  const priority = p => p.id === selectedId ? -1 : markerPriority(p.type);
  const ordered = [...markers].sort((a,b) => priority(a)-priority(b) || (a.id < b.id ? -1 : Number(a.id > b.id)));
  const clusters=[];
  const gap=(2*PIN_RADIUS/scale)**2;
  for(const marker of ordered){
    let nearest=null,distance=gap;
    for(const pin of clusters){
      const delta=(marker.x-pin.anchor.x)**2+(marker.z-pin.anchor.z)**2;
      if(delta<distance){nearest=pin;distance=delta;}
    }
    if(nearest)nearest.members.push(marker);
    else clusters.push({anchor:marker,members:[marker]});
  }
  return clusters.map(pin=>({...pin,ids:pin.members.map(marker=>marker.id).sort()}));
}

function overlaps(a,b) {
  return a.x < b.x+b.w && a.x+a.w > b.x && a.y < b.y+b.h && a.y+a.h > b.y;
}

function sameRects(a,b) {
  return a.length===b.length && a.every(({x,y,w,h},i)=>x===b[i].x && y===b[i].y && w===b[i].w && h===b[i].h);
}

function controlRect(element, canvas, left, width, height) {
  if(!element || element.hidden)return null;
  const box=element.getBoundingClientRect();
  if(!box.width || !box.height)return null;
  const x=Math.max(0,box.left-left-4), y=Math.max(0,box.top-canvas.top-4);
  const right=Math.min(width,box.right-left+4), bottom=Math.min(height,box.bottom-canvas.top+4);
  return right>x && bottom>y ? {x,y,w:right-x,h:bottom-y} : null;
}

function insidePinView(point,view) {
  return point.x>=0 && point.x<=view.w && point.y>=0 && point.y<=view.h;
}

function gridStep(scale) {
  const decade = 10 ** Math.floor(Math.log10(80 / scale));
  return [1, 2, 5, 10].map(n => n * decade).find(n => n * scale >= 55);
}

export function chooseLayer(layers, p) {
  const nearby=layers.filter(layer=>withinFootprint(p,layer));
  if(!finite(p?.y) && nearby.some(hasHeight))return null;
  const candidates=finite(p?.y) ? nearby.filter(layer=>inHeight(p,layer)) : nearby;
  const bounded=candidates.filter(hasHeight);
  if(bounded.length)return bounded.length===1 ? bounded[0] : null;
  if(candidates.length<2)return candidates[0] || null;
  // A smaller, contained footprint is more specific than an enclosing area map.
  return candidates.find(layer=>candidates.every(other=>other===layer ||
    area(layer)<area(other) && inside({x:layer.bounds.minX,z:layer.bounds.minZ},other.bounds) &&
    inside({x:layer.bounds.maxX,z:layer.bounds.maxZ},other.bounds))) || null;
}

// Older catalogs give native artwork a separate physical floor identifier.
const mapFloorId=layer=>layer.floorId || layer.terrainId || layer.id;

function usable(l) {
  return l?.kind==="game-art" && typeof l.id==="string" && l.id && typeof l.image === "string" && l.bounds &&
    l.worldToPixel?.length === 6 && l.worldToPixel.every(finite) &&
    Math.abs(l.worldToPixel[0]*l.worldToPixel[4] - l.worldToPixel[1]*l.worldToPixel[3]) > 1e-10;
}

const atlasImageUrl=layer=>layer && "/atlas/"+encodeURIComponent(layer.image);
const savedFogUrl=fog=>{
  const url=fog?.url;
  return typeof url==="string" && /^\/(?![\\/])/.test(url) && !url.includes("\\") ? url : undefined;
};

const emptyLayers=Object.freeze([]);
const atlasCache=new WeakMap();

function regionLayers(manifest,region) {
  const definitions=region && manifest?.regions?.[region]?.layers;
  if(!Array.isArray(definitions))return emptyLayers;
  let layers=atlasCache.get(definitions);
  if(!layers){
    layers=definitions.filter(usable).map(artwork=>({...artwork,id:mapFloorId(artwork),artwork}));
    atlasCache.set(definitions,layers);
  }
  return layers;
}

export function memberRegion(frame,member) {
  const regionName=value=>typeof value==="string" && value.trim() ? value : "";
  if(!member)return "";
  if(Object.hasOwn(member,"region"))return regionName(member.region);
  const legacy=!frame?.focusId && frame?.party?.length===1 && frame.party[0].id===member.id;
  return member.id && (member.id===frame?.focusId || legacy) ? regionName(frame.region) : "";
}

export function memberMapArea(manifest,frame,member) {
  const region=memberRegion(frame,member);
  const layer=region && located(member) ? chooseLayer(regionLayers(manifest,region),member) : null;
  return {region,layer};
}

function matchingSavedCheckpoint(overlay, context) {
  return Boolean(overlay && context?.campaign && overlay.campaign===context.campaign &&
    context.sessionId && overlay.sessionId===context.sessionId && overlay.region===context.region &&
    (context.checkpointSequence==null || overlay.sequence===context.checkpointSequence));
}

export function matchingSavedOverlay(overlay, context, layer, physical) {
  return matchingSavedCheckpoint(overlay,context) && layer?.kind==="game-art" && overlay.layerId===layer.id &&
    physical?.id===mapFloorId(layer);
}

function hasMarkerGrant(grants, viewer, owner) {
  return Array.isArray(grants) && (grants.includes(viewer) || (owner && grants.includes(owner))) &&
    grants.every(id=>typeof id==="string" && ACTOR_UUID.test(id));
}

function savedMarkerVisible(marker, live, viewer, owner) {
  if(!marker || typeof marker!=="object")return false;
  if(marker.type==="waypoint")return live===null && hasMarkerGrant(marker.visibleTo,viewer,owner);
  return Object.hasOwn(marker,"visibleTo") || marker.visibility==="actors" ? hasMarkerGrant(marker.visibleTo,viewer) : true;
}

function liveWaypointVisible(row, region, viewer, owner) {
  return row?.region===region && typeof row.id==="string" && row.id && typeof row.label==="string" && row.label.trim() &&
    finite(row.y) && hasMarkerGrant(row.visibleTo,viewer,owner);
}

function markerDisplayLabel(marker) {
  const objectives=Array.isArray(marker.journal) ? marker.journal.length : 0;
  return marker.type==="quest" && objectives>1 ? `${marker.label} · ${objectives} objectives` : marker.label;
}

function sameWaypointRows(previous, next) {
  return previous===next || Boolean(previous && next && previous.length===next.length && next.every((row,i)=>{
    const old=previous[i];
    if(row===old)return true;
    if(!row || !old || row.id!==old.id || row.label!==old.label || row.region!==old.region ||
       row.x!==old.x || row.y!==old.y || row.z!==old.z)return false;
    const grants=row.visibleTo, before=old.visibleTo;
    return grants===before || (Array.isArray(grants) && Array.isArray(before) &&
      grants.length===before.length && grants.every((actor,index)=>actor===before[index]));
  }));
}

export class PartyMap {
  constructor(manifest, onSelect) {
    this.manifest = manifest;
    this.onSelect = onSelect;
    this.canvas = document.getElementById("map");
    this.pane=this.createPane();
    this.zoomLayer = null;
    this.scale = 7; // screen pixels per world metre
    this.center = {x:0, z:0};
    this.follow = true;
    this.images = new Map();
    this.imageSources = {};
    this.detailImages=new DetailImages(files=>{
      if(this.pane.detailFiles===files)this.pane.rasterKey=null;
      this.queue();
    });
    this.transitions = new Map();
    this.revision = 0;
    this.snapCamera = true;
    this.snapScene = true;
    this.reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    this.manualLayer = null;
    this.inspection=null;
    this.layerMenu = document.getElementById("map-layer");
    this.region = null;
    this.hasPosition=false;
    this.memberFloors=new Map();
    this.savedOverlay = null;
    this.showSavedFog = false;
    this.liveWaypointRows=null;
    this.waypointOwner=null;
    this.pinPreferences={quests:false,locations:false,waypoints:false,selectedId:null};
    this.members = [];
    this.lastFrame = null;
    this.anchor = null;
    this.pointers = new Map();
    this.pinch = null;
    this.queued = false;
    this.attachControls();
    this.obstructionPanel=null;
    this.obstructionDirty=true;
    this.mapControls=MAP_CONTROLS.map(selector=>document.querySelector(selector)).filter(Boolean);
    this.focusLabels=new WeakMap();
    this.observer = new ResizeObserver(entries => {
      for(const {target} of entries){
        const actor=this.focusLabels.get(target);
        if(actor)actor.plateSize=null;
        else this.obstructionDirty=true;
      }
      this.queue();
    });
    this.observer.observe(this.canvas);
    this.observer.observe(this.pane.scaleBar);
    for(const control of this.mapControls)this.observer.observe(control);
    const resetMotion=()=>{
      this.lastFrame=null;this.lastFrameTime=null;this.transitions.clear();
      if(document.hidden)this.detailImages.request(NO_DETAIL_TILES);
      this.snapScene=true;this.queue();
    };
    document.addEventListener("visibilitychange",resetMotion);
    this.reducedMotion.addEventListener("change",resetMotion);
  }

  attachControls() {
    const c = this.canvas;
    document.getElementById("zoom-in").onclick = () => this.zoom(1.4);
    document.getElementById("zoom-out").onclick = () => this.zoom(1/1.4);
    document.getElementById("recenter").onclick = () => this.recenter();
    this.layerMenu.onchange = () => {
      if(this.inspection)this.recenter();
      this.manualLayer=this.layerMenu.value || null;
      this.queue();
    };
    c.addEventListener("pointerdown", e => {
      if (e.button!==0 || this.pointers.size>=2 || !this.w || !this.h || !this.hasPosition) return;
      this.pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
      c.setPointerCapture(e.pointerId);
      if(this.pointers.size===1) {
        const center=this.follow && !this.snapCamera ? this.displayCenter() : {...this.center};
        this.anchor={id:e.pointerId,x:e.clientX,y:e.clientY,center,moved:false};
      } else {
        this.hoverPin(null);
        const g=this.fingerGeometry(c.getBoundingClientRect());
        if(this.follow && !this.snapCamera)this.center=this.displayCenter();
        this.pinch={distance:g.distance,scale:this.scale,
          worldX:this.center.x+(g.x-this.w/2)/this.scale,
          worldZ:this.center.z-(g.y-this.h/2)/this.scale};
        this.anchor=null;this.follow=false;
      }
    });
    c.addEventListener("pointermove", e => {
      if(!this.pointers.has(e.pointerId)){
        if(e.pointerType==="mouse" || e.pointerType==="pen")this.hoverPin(this.pinAt(e));
        return;
      }
      this.pointers.set(e.pointerId,{x:e.clientX,y:e.clientY});
      if(this.pinch) {
        const g=this.fingerGeometry(), start=this.pinch;
        this.scale=clamp(start.scale*g.distance/start.distance,0.45,60);
        this.center={x:start.worldX-(g.x-this.w/2)/this.scale,
                     z:start.worldZ+(g.y-this.h/2)/this.scale};
        this.queue();return;
      }
      const a=this.anchor;
      if (!a || a.id !== e.pointerId) return;
      const dx=e.clientX-a.x, dy=e.clientY-a.y;
      if (Math.hypot(dx,dy)>3 || a.moved) {
        this.hoverPin(null);
        a.moved = true;
        this.follow = false;
        this.center = {x:a.center.x-dx/this.scale, z:a.center.z+dy/this.scale};
        this.queue();
      }
    });
    const finishPointer=(e,allowTap)=>{
      if(!this.pointers.delete(e.pointerId))return;
      const a=this.anchor;
      this.anchor=null;this.pinch=null;
      if(this.pointers.size) {
        const [id,p]=this.pointers.entries().next().value;
        this.anchor={id,...p,center:{...this.center},moved:true};
      }
      if (allowTap && a?.id===e.pointerId && !a.moved) {
        let radius=e.pointerType==="touch" ? 22 : 15, selected=null;
        for(const [id,actor] of this.pane.actors) {
          const point=actor.node.getBoundingClientRect();
          const distance=Math.hypot(point.left-e.clientX,point.top-e.clientY);
          if(distance<=radius){radius=distance;selected=id;}
        }
        const pin=this.pinAt(e);
        if(selected && (!pin || radius<=13))this.onSelect(selected);
        else if(pin)this.activatePin(pin);
      }
    };
    c.addEventListener("pointerup",e=>finishPointer(e,true));
    c.addEventListener("pointercancel",e=>finishPointer(e,false));
    c.addEventListener("lostpointercapture",e=>finishPointer(e,false));
    c.addEventListener("pointerleave",()=>this.hoverPin(null));
    c.addEventListener("wheel", e => {
      e.preventDefault();
      this.zoom(e.deltaY < 0 ? 1.2 : 1/1.2);
    }, {passive:false});
    c.addEventListener("keydown", e => {
      if(e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.isComposing || !this.hasPosition)return;
      const shift = 50/this.scale;
      const directions = {ArrowLeft:[-shift,0],ArrowRight:[shift,0],ArrowUp:[0,shift],ArrowDown:[0,-shift]};
      if (directions[e.key]) {
        e.preventDefault();
        const [x,z] = directions[e.key];
        if(this.follow)this.center=this.displayCenter();
        this.center.x+=x; this.center.z+=z; this.follow=false; this.queue();
      } else if (["+","=","-","Home"].includes(e.key)) {
        e.preventDefault();
        if (e.key === "Home") this.recenter();
        else this.zoom(e.key === "-" ? 1/1.4 : 1.4);
      }
    });
  }

  fingerGeometry({left,top}=this) {
    const [a,b]=this.pointers.values();
    return {x:(a.x+b.x)/2-left,y:(a.y+b.y)/2-top,
            distance:Math.max(1,Math.hypot(a.x-b.x,a.y-b.y))};
  }

  setObstruction(panel) {
    if(this.obstructionPanel===panel)return;
    if(this.obstructionPanel)this.observer.unobserve(this.obstructionPanel);
    this.obstructionPanel=panel;
    if(panel)this.observer.observe(panel);
    this.invalidateObstructions();
  }

  invalidateObstructions() {
    this.obstructionDirty=true;
    this.queue();
  }

  measureObstructions(canvas) {
    if(!this.obstructionDirty)return;
    this.obstructionDirty=false;
    const pane=this.pane;
    const next=[...this.mapControls,this.obstructionPanel,pane.scaleBar]
      .map(control=>controlRect(control,canvas,canvas.left,this.w,this.h)).filter(Boolean);
    if(!sameRects(pane.obstructions,next))pane.obstructions=next;
  }

  setSavedOverlay(overlay) {
    const previous=this.savedOverlay;
    if(previous===overlay)return;
    if(previous?.fog?.url && (previous.fog.url!==overlay?.fog?.url || previous.campaign!==overlay.campaign ||
       previous.sequence!==overlay.sequence || previous.sessionId!==overlay.sessionId || previous.savedAt!==overlay.savedAt)) {
      this.forgetImage(previous.fog.url);
    }
    this.savedOverlay=overlay;
    this.queue();
  }

  setSavedOverlayVisibility({fog,pins}) {
    if(pins!==undefined)this.setPinPreferences({quests:pins,locations:pins,waypoints:pins});
    if(fog!==undefined && Boolean(fog)!==this.showSavedFog){this.showSavedFog=Boolean(fog);this.queue();}
  }

  setPinPreferences({quests=this.pinPreferences.quests,locations=this.pinPreferences.locations,
    waypoints=this.pinPreferences.waypoints,selectedId=this.pinPreferences.selectedId}={}) {
    const next={quests:Boolean(quests),locations:Boolean(locations),waypoints:Boolean(waypoints),selectedId:selectedId || null};
    const old=this.pinPreferences;
    if(old.quests===next.quests && old.locations===next.locations && old.waypoints===next.waypoints &&
       old.selectedId===next.selectedId)return;
    this.pinPreferences=next;
    this.queue();
  }

  centerOnPin(marker) {
    const selected=this.availableDestinations().find(pin=>pin.id===marker?.id);
    if(!selected)return false;
    const floor=selected.otherFloor ? chooseLayer(this.layers,selected) : null;
    if(floor || this.inspection)this.manualLayer=null;
    this.inspection=floor ? {id:selected.id,floor} : null;
    const category=MARKER_CATEGORIES[selected.type];
    this.setPinPreferences({[category]:true,selectedId:selected.id});
    this.hoverPin(null);
    this.follow=false;this.snapCamera=true;
    this.center={x:selected.x,z:selected.z};
    this.queue();
    return true;
  }

  zoom(factor) {
    if(!this.hasPosition)return;
    this.hoverPin(null);
    this.scale=clamp(this.scale*factor,0.45,60);
    this.queue();
  }

  recenter() {
    this.manualLayer=null;
    this.inspection=null;
    this.follow=true;this.snapCamera=true;
    if (this.hasPosition) this.center={x:this.focus.x,z:this.focus.z};
    this.queue();
  }

  displayCenter() {
    const pane=this.pane;
    if(!pane.origin || !this.w || !this.h)return {...this.center};
    const world=pane.camera.node.getBoundingClientRect(), viewport=pane.node.getBoundingClientRect();
    const scale=pane.tile.scale;
    return {x:pane.origin.x-(world.left-viewport.left-viewport.width/2)/scale,
            z:pane.origin.z+(world.top-viewport.top-viewport.height/2)/scale};
  }

  suspend() {
    if(this.suspended)return;
    this.suspended=true;this.snapScene=true;
    this.detailImages.request(NO_DETAIL_TILES);
    this.lastFrame=null;this.lastFrameTime=null;this.transitions.clear();
  }

  // The reader has established that only the sample sequence and timestamp changed.
  acceptHeartbeat(sequence) {
    if(this.suspended || this.snapScene || this.lastFrame==null || sequence<this.lastFrame)return false;
    if(sequence===this.lastFrame)return true;
    const stamp=performance.now();
    if(stamp-this.lastFrameTime>STALE_MOTION_MS)return false;
    this.transitions.clear();
    this.lastFrame=sequence;this.lastFrameTime=stamp;
    return true;
  }

  update(frame, focus, source, pick=false, campaign=null, savedSequence=null) {
    this.suspended=false;
    if(this.inspection && this.follow)this.recenter();
    const region=memberRegion(frame,focus);
    const preparing=source==="live" && this.manifest.preparingRegions?.includes(region);
    const failed=source==="live" && this.manifest.unavailableRegions?.includes(region);
    const preparation=preparing ? "preparing" : failed ? "unavailable" : "";
    const changedPreparation=this.preparation!==preparation;
    this.preparation=preparation;
    const checkpointSequence=source==="save" || frame.sessionId?.startsWith("save:") ? frame.sequence : savedSequence;
    const changedCheckpoint=this.savedOverlayContext?.checkpointSequence!==checkpointSequence;
    this.savedOverlayContext={campaign,sessionId:frame.sessionId,region,checkpointSequence};
    const changedArea = this.session !== frame.sessionId || this.region !== region || this.campaign !== campaign;
    const changedFocus = this.focus?.id !== focus.id;
    const previous=new Map(this.members.map(p=>[p.id,p]));
    const previousFloors=this.memberFloors, previousFloor=this.focusFloor;
    const hadPosition=this.hasPosition;
    this.hasPosition=Boolean(region && located(focus));
    const changedPositionState=hadPosition!==this.hasPosition;
    if (changedArea || changedPositionState) {
      this.session=frame.sessionId;this.region=region;this.campaign=campaign;this.zoomLayer=null;
      this.scale=7;this.lastFrame=null;this.lastFrameTime=null;
    }
    if (changedArea || changedFocus || changedPositionState) {
      this.manualLayer=null;this.inspection=null;this.follow=true;this.snapCamera=true;
      this.pointers.clear();this.anchor=null;this.pinch=null;this.hoverPin(null);
    }
    this.focus=focus;
    const owner=focus.ownerId;
    // The feed resolves these edges against the current roster before publishing them.
    const waypointOwner=typeof owner==="string" && ACTOR_UUID.test(owner) && owner!==focus.id &&
      frame.party.some(member=>member.id===owner) && frame.party.some(member=>member.id===focus.id && member.ownerId===owner) ? owner : null;
    const changedWaypointOwner=this.waypointOwner!==waypointOwner;
    this.waypointOwner=waypointOwner;
    const waypointRows=source==="live" && Array.isArray(frame.waypoints) ? frame.waypoints : null;
    const changedWaypoints=!sameWaypointRows(this.liveWaypointRows,waypointRows);
    if(changedWaypoints)this.liveWaypointRows=waypointRows;
    this.members=this.hasPosition ? frame.party.filter(p=>located(p) && memberRegion(frame,p)===region) : [];
    const layers=regionLayers(this.manifest,region);
    const changedAtlas=layers!==this.layers;
    if(changedAtlas){
      this.layers=layers;this.revision++;
    }
    this.memberFloors=new Map(this.members.map(member=>{
      const old=previous.get(member.id);
      const unchanged=!changedAtlas && old && old.x===member.x && old.y===member.y && old.z===member.z;
      return [member.id,unchanged ? previousFloors.get(member.id) : chooseLayer(this.layers,member)];
    }));
    this.focusFloor=this.hasPosition ? this.memberFloors.get(focus.id) || null : null;
    this.ambiguousFloor=this.hasPosition && !this.focusFloor && this.layers.some(layer=>withinFootprint(focus,layer));
    const changedFloor=previousFloor?.id!==this.focusFloor?.id;
    if (changedFloor && !this.manualLayer) {this.inspection=null;this.follow=true;this.snapCamera=true;}
    if (pick || changedFocus) {this.inspection=null;this.follow=true;this.snapCamera=true;}
    const oldCenter=this.center;
    if (!this.hasPosition) this.center={x:0,z:0};
    else if (this.follow) this.center={x:focus.x,z:focus.z};
    const sourceChanged=source!==this.source;
    const stamp=performance.now(), gap=stamp-this.lastFrameTime;
    const fresh=frame.sequence!==this.lastFrame;
    const sceneInterrupted=changedArea || changedPositionState || changedFloor || changedAtlas || sourceChanged ||
      (fresh && (this.lastFrame===null || frame.sequence<this.lastFrame || gap>STALE_MOTION_MS));
    const interrupted=changedFocus || sceneInterrupted;
    const visualChange=this.members.length!==previous.size || this.members.some(p=>{
        const old=previous.get(p.id);
        return !old || p.x!==old.x || p.y!==old.y || p.z!==old.z || p.name!==old.name ||
          previousFloors.get(p.id)!==this.memberFloors.get(p.id);
    });
    if(fresh || interrupted){
      const moving=this.transitions;
      this.transitions=new Map();
      if(visualChange && source==="live" && !interrupted && !document.hidden && !this.reducedMotion.matches && this.canvas.getClientRects().length){
        // Don't rewrite every actor's CSS timing for sub-frame jitter at the normal 4 Hz cadence.
        const stride=Math.abs(gap-250)<=5 ? 250 : Math.round(Math.min(gap,MAX_STRIDE_MS));
        for(const p of this.members){
          const old=previous.get(p.id);
          if(!old || (old.x===p.x && old.z===p.z))continue;
          const distance=Math.hypot(p.x-old.x,p.z-old.z);
          // A discontinuous jump or a change of physical floor has no verified path between the samples.
          const floor=this.memberFloors.get(p.id);
          if(distance>clamp(gap*.024,6,14) || Math.abs(p.y-old.y)>4 ||
             previousFloors.get(p.id)!==floor || (!floor && this.layers.length))continue;
          // Start moving on the first report; sustain an even speed on the following strides.
          this.transitions.set(p.id,moving.has(p.id) ? stride : Math.min(stride,FIRST_STRIDE_MS));
        }
      }
      this.lastFrame=frame.sequence;this.lastFrameTime=stamp;
    }
    this.source=source;
    this.snapScene ||= sceneInterrupted;
    if(changedPreparation || visualChange || changedAtlas || changedFocus || changedCheckpoint || changedWaypoints ||
       changedWaypointOwner || this.snapScene || pick ||
       oldCenter.x!==this.center.x || oldCenter.z!==this.center.z)this.queue();
  }

  queue() {
    if (this.queued) return;
    this.queued=true;
    requestAnimationFrame(()=>{this.queued=false;this.draw();});
  }

  screen(p) {
    return project(p,this);
  }

  setImageSources(artwork,fog) {
    const previous=this.imageSources;
    if(previous.artwork===artwork && previous.fog===fog)return;
    this.imageSources={artwork,fog};
    this.trimImages();
  }

  activeImage(url) {
    const {artwork,fog}=this.imageSources;
    return url===artwork || url===fog;
  }

  forgetImage(url) {
    const entry=this.images.get(url);
    if(!entry)return;
    entry.image.onload=entry.image.onerror=null;
    this.images.delete(url);
  }

  trimImages() {
    // Keep the current floor's full-resolution sources and a small allowance
    // for recently visited floors. Measure using source pixels, not file size.
    let count=0,pixels=0;
    for(const [url,entry] of [...this.images].reverse()){
      if(this.activeImage(url))continue;
      if(count>=RECENT_IMAGE_COUNT || pixels+entry.pixels>RECENT_IMAGE_PIXELS)this.forgetImage(url);
      else{count++;pixels+=entry.pixels;}
    }
  }

  imageAt(url) {
    const cached=this.images.get(url);
    if(cached && (cached.failedAt===undefined || performance.now()-cached.failedAt<IMAGE_RETRY_MS)){
      this.images.delete(url);this.images.set(url,cached);
      return cached.image;
    }
    if(cached)this.forgetImage(url);
    const img=new Image(), entry={image:img,pixels:0};
    this.images.set(url,entry);
    img.onload=img.onerror=()=>{
      if(this.images.get(url)!==entry)return;
      img.onload=img.onerror=null;
      entry.pixels=img.naturalWidth*img.naturalHeight;
      if(!entry.pixels)entry.failedAt=performance.now();
      this.trimImages();
      if(this.activeImage(url)){
        if(url===this.imageSources.artwork)this.revision++;
        this.queue();
      }
    };
    img.src=url;
    return img;
  }

  selectLayer() {
    const auto=this.focusFloor;
    const near=this.hasPosition ? this.layers.filter(l=>withinFootprint(this.focus,l)).sort((a,b)=>area(b)-area(a) || (a.floor||0)-(b.floor||0)) : [];
    if(this.inspection && !this.inspectionMarkers().some(row=>row.id===this.inspection.id))this.recenter();
    const inspected=this.inspection?.floor;
    if(inspected && !near.includes(inspected))near.push(inspected);
    if (this.manualLayer && !near.some(l=>l.id===this.manualLayer)) this.manualLayer=null;
    const selected=inspected || near.find(l=>l.id===this.manualLayer) || auto;
    const menuKey=JSON.stringify([auto?.id,...near.map(l=>[l.id,l.name])]);
    if (menuKey!==this.menuKey) {
      this.menuKey=menuKey;
      this.layerMenu.replaceChildren(new Option("Auto"+(auto ? " · "+auto.name : ""),""),...near.map(l=>new Option(l.name,l.id)));
    }
    const value=inspected?.id || this.manualLayer || "", layerControl=document.getElementById("layer-control");
    if(this.layerMenu.value!==value)this.layerMenu.value=value;
    if(layerControl.hidden!==(near.length<2))layerControl.hidden=near.length<2;
    this.active=selected;
    return selected;
  }

  cropPlan(layer,range,visible,limit=Infinity) {
    if(!range)return null;
    const {level,ratioX,ratioY,col0,col1,row0,row1}=range;
    const {tileSize,gutter}=layer.detailTiles;
    const front=tileWindow(layer,visible,level,tileSize);
    const files=[], viewport=[], cells=[];
    let complete=true, failed=false, retry=false, drawn=false;
    for(let row=row0;row<=row1;row++)for(let col=col0;col<=col1;col++){
      const x=col*tileSize, y=row*tileSize;
      const w=Math.min(tileSize,level.width-x), h=Math.min(tileSize,level.height-y);
      const name=level.tiles[row*level.cols+col];
      let image=null;
      if(name!==null){
        if(typeof name==="string" && NATIVE_TILE_NAME.test(name)){
          files.push(name);
          if(files.length>limit)return null;
          if(front && row>=front.row0 && row<=front.row1 && col>=front.col0 && col<=front.col1)viewport.push(name);
          const entry=this.detailImages.entries.get(name), decoded=entry?.image;
          if(decoded?.naturalWidth===w+2*gutter && decoded.naturalHeight===h+2*gutter)image=decoded;
          else if(decoded || entry?.failedAt!==undefined){
            failed=true;
            retry ||= entry.failedAt!==undefined && performance.now()-entry.failedAt>=IMAGE_RETRY_MS;
          }
        }else failed=true;
        if(!image){complete=false;continue;}
        drawn=true;
      }
      cells.push({x:x/ratioX,y:y/ratioY,w:w/ratioX,h:h/ratioY,image});
    }
    return {files,viewport,cells,complete,failed,retry,drawn,gx:gutter/ratioX,gy:gutter/ratioY};
  }

  requestCropPlan(pane,coarse,fine) {
    const ordered=new Set(), milestones=[];
    // Paint the visible overview first, then visible detail. Overscan follows both.
    if(coarse){
      for(const name of coarse.viewport)ordered.add(name);
      milestones.push(ordered.size);
      for(const name of fine?.viewport || [])ordered.add(name);
      milestones.push(ordered.size);
      for(const name of coarse.files)ordered.add(name);
    }
    for(const name of fine?.files || [])ordered.add(name);
    const files=[...ordered], previous=pane.detailFiles || NO_DETAIL_TILES;
    const previousMilestones=pane.detailMilestones || NO_DETAIL_TILES;
    if(coarse?.retry || fine?.retry || files.length!==previous.length || files.some((name,i)=>name!==previous[i]) ||
       milestones.length!==previousMilestones.length || milestones.some((end,i)=>end!==previousMilestones[i])){
      pane.detailFiles=files.length ? files : NO_DETAIL_TILES;
      pane.detailMilestones=milestones;
    }
  }

  drawImage(layer,view,pane) {
    const visible={center:this.center,w:this.w,h:this.h,scale:view.scale};
    const fine=this.cropPlan(layer,detailWindow(layer,view,view.dpr),visible);
    const detail=layer.detailTiles;
    const baseLevel=!fine?.complete && layer.kind==="game-art" && validTileLayout(detail) && detail.levels.find(level=>
      level?.width===layer.width && level?.height===layer.height && validTileLevel(level,detail.tileSize));
    const baseRange=baseLevel && tileWindow(layer,view,baseLevel,detail.tileSize);
    const coarse=baseRange ? this.cropPlan(layer,baseRange,visible,MAX_OVERVIEW_CROPS) : null;
    this.requestCropPlan(pane,coarse,fine);
    if(baseLevel && !baseRange)return true;

    const img=!fine?.complete && (!coarse || coarse.failed) ? this.imageAt(atlasImageUrl(layer)) : null;
    const previewReady=img?.complete && img.naturalWidth>0;
    pane.artLoading=Boolean((img && !img.complete) || (pane.detailFiles || NO_DETAIL_TILES).some(name=>{
      const entry=this.detailImages.entries.get(name);
      return !entry || entry.loading;
    }));
    if(!previewReady && !coarse?.cells.length && !fine?.cells.length)return false;

    // Invert the atlas' world-to-pixel affine and place pixels in world space.
    const [a,b,c,d,e,f]=layer.worldToPixel;
    const det=a*e-b*d;
    const ctx=view.ctx;
    ctx.save();
    ctx.translate(view.w/2,view.h/2);
    ctx.scale(view.scale,-view.scale);
    ctx.translate(-view.center.x,-view.center.z);
    ctx.transform(e/det,-d/det,-b/det,a/det,(b*f-e*c)/det,(d*c-a*f)/det);
    if(previewReady)ctx.drawImage(img,0,0,layer.width || img.naturalWidth,layer.height || img.naturalHeight);
    if(coarse?.cells.length || fine?.cells.length){
      const matrix=ctx.getTransform();
      // In north-up artwork the gutter rectangle can be projected once in device space.
      // Keep the same integer clip edges and fractional image destination used by filtering.
      const deviceSpace=matrix.b===0 && matrix.c===0 && matrix.a>0 && matrix.d>0;
      if(deviceSpace)ctx.setTransform(1,0,0,1,0,0);
      if(!previewReady && coarse){
        for(const cell of coarse.cells)if(cell.image)this.drawDetailCell(ctx,matrix,cell,coarse.gx,coarse.gy,false,deviceSpace);
      }
      if(fine){
        const replace=previewReady || Boolean(coarse?.drawn);
        for(const cell of fine.cells)if(cell.image || replace)this.drawDetailCell(ctx,matrix,cell,fine.gx,fine.gy,replace,deviceSpace);
      }
    }
    ctx.restore();
    return Boolean(fine?.complete || fine?.drawn || previewReady || coarse?.complete || coarse?.drawn);
  }

  drawDetailCell(ctx,m,cell,gx,gy,replacePreview,deviceSpace) {
    const {x,y,w,h,image}=cell;
    ctx.save();ctx.beginPath();
    if(m.b===0 && m.c===0){
      // Adjacent pieces share a device-pixel boundary even at fractional zoom.
      // The native gutter on each side supplies the pixels used for filtering.
      const left=Math.round(m.a*x+m.e), right=Math.round(m.a*(x+w)+m.e);
      const top=Math.round(m.d*y+m.f), bottom=Math.round(m.d*(y+h)+m.f);
      if(!deviceSpace)ctx.setTransform(1,0,0,1,0,0);
      ctx.rect(left,top,right-left,bottom-top);ctx.clip();
      if(replacePreview){ctx.fillStyle=MAP_GROUND;ctx.fillRect(left,top,right-left,bottom-top);}
      if(!deviceSpace)ctx.setTransform(m.a,m.b,m.c,m.d,m.e,m.f);
    }else{
      ctx.rect(x,y,w,h);ctx.clip();
      if(replacePreview){ctx.fillStyle=MAP_GROUND;ctx.fillRect(x,y,w,h);}
    }
    if(image){
      if(deviceSpace)ctx.drawImage(image,m.a*(x-gx)+m.e,m.d*(y-gy)+m.f,m.a*(w+2*gx),m.d*(h+2*gy));
      else ctx.drawImage(image,x-gx,y-gy,w+2*gx,h+2*gy);
    }
    ctx.restore();
  }

  markerFloor() {
    const physical=this.focusFloor;
    if(this.suspended || !physical)return null;
    if(this.manualLayer && this.manualLayer!==physical.id &&
       this.layers.some(layer=>layer.id===this.manualLayer && withinFootprint(this.focus,layer)))return null;
    return physical;
  }

  canShowCheckpoint() {
    return this.source==="live" || this.source==="save" ||
      (this.source==="lastSeen" && this.savedOverlayContext?.checkpointSequence!=null);
  }

  availableSavedOverlay() {
    if(!this.savedOverlay || !this.canShowCheckpoint())return null;
    const physical=this.markerFloor();
    if(!physical)return null;
    return matchingSavedOverlay(this.savedOverlay,this.savedOverlayContext,physical.artwork,physical) ? this.savedOverlay : null;
  }

  // Null means live coverage is unavailable. A stable empty array means the
  // selected character has no live waypoints on this floor.
  availableLiveWaypoints() {
    const rows=this.liveWaypointRows;
    if(this.source!=="live" || !rows)return null;
    const floor=this.markerFloor();
    if(!floor)return null;
    if(!rows.length)return NO_MARKERS;
    const {layers,region,waypointOwner:owner}=this, viewer=this.focus.id;
    const previous=this.liveWaypointScope;
    if(previous?.rows===rows && previous.layers===layers && previous.floor===floor &&
       previous.region===region && previous.viewer===viewer && previous.owner===owner)return previous.markers;
    const markers=[];
    for(const row of rows){
      if(liveWaypointVisible(row,region,viewer,owner) &&
         withinFootprint(row,floor.artwork) && chooseLayer(layers,row)===floor){
        markers.push({...row,type:"waypoint",live:true});
      }
    }
    const result=markers.length ? markers : NO_MARKERS;
    this.liveWaypointScope={rows,layers,floor,region,viewer,owner,markers:result};
    return result;
  }

  // The finder and map pins share the same scoped rows and stable identities.
  availableSavedMarkers() {
    const overlay=this.availableSavedOverlay();
    const live=this.availableLiveWaypoints();
    if(!overlay)return live || NO_MARKERS;
    const {layers,focusFloor:floor,waypointOwner:owner}=this, viewer=this.focus.id;
    const previous=this.savedMarkerScope;
    if(previous?.overlay===overlay && previous.live===live && previous.layers===layers &&
       previous.floor===floor && previous.viewer===viewer && previous.owner===owner)return previous.markers;
    const saved=Array.isArray(overlay.markers) ? overlay.markers.filter(marker=>savedMarkerVisible(marker,live,viewer,owner) &&
      withinFootprint(marker,floor.artwork) && chooseLayer(layers,marker)===floor) : NO_MARKERS;
    const markers=live?.length && saved.length ? [...saved,...live] : live?.length ? live : saved;
    this.savedMarkerScope={overlay,live,layers,floor,viewer,owner,markers};
    return markers;
  }

  // Off-floor destinations are available to the finder. The normal map and fog
  // stay scoped to the character until a destination is opened for inspection.
  availableDestinations() {
    const local=this.availableSavedMarkers(), {source,layers,focusFloor:actual}=this;
    if(this.suspended || !actual || layers.length<2 || !this.canShowCheckpoint())return local;
    const context=this.savedOverlayContext;
    const overlay=context.checkpointSequence!=null && matchingSavedCheckpoint(this.savedOverlay,context) ? this.savedOverlay : null;
    const live=source==="live" ? this.liveWaypointRows : null;
    if(!overlay && !live?.length)return local;
    const {region,waypointOwner:owner}=this, viewer=this.focus.id;
    const previous=this.destinationScope;
    if(previous?.local===local && previous.overlay===overlay && previous.live===live && previous.layers===layers &&
       previous.actual===actual && previous.region===region && previous.viewer===viewer && previous.owner===owner)return previous.rows;

    const extra=[];
    const seen=new Set(local.map(row=>row.id));
    const add=(row,floor)=>{
      if(!floor || floor===actual || !floor.name || seen.has(row.id))return;
      extra.push({...row,otherFloor:floor.name});
      seen.add(row.id);
    };
    const savedFloor=overlay && layers.find(floor=>floor.artwork.id===overlay.layerId);
    if(savedFloor && savedFloor!==actual && Array.isArray(overlay.markers)){
      for(const row of overlay.markers){
        if((row?.type==="quest" || row?.type==="waypoint") && savedMarkerVisible(row,live,viewer,owner) &&
           finite(row.y) && chooseLayer(layers,row)===savedFloor)add(row,savedFloor);
      }
    }
    for(const row of live || NO_MARKERS){
      if(!liveWaypointVisible(row,region,viewer,owner))continue;
      const floor=chooseLayer(layers,row);
      if(floor && floor!==actual)add({...row,type:"waypoint",live:true},floor);
    }
    const rows=extra.length ? [...local,...extra] : local;
    this.destinationScope={local,overlay,live,layers,actual,region,viewer,owner,rows};
    return rows;
  }

  inspectionMarkers() {
    const destinations=this.availableDestinations(), floor=this.inspection?.floor;
    if(!floor || !this.layers.includes(floor))return NO_MARKERS;
    const previous=this.inspectionScope;
    if(previous?.destinations===destinations && previous.floor===floor)return previous.rows;
    const rows=destinations.filter(row=>row.otherFloor && chooseLayer(this.layers,row)===floor);
    this.inspectionScope={destinations,floor,rows};
    return rows;
  }

  displayedMarkers() {
    return this.inspection ? this.inspectionMarkers() : this.availableSavedMarkers();
  }

  recordFogReveal(overlay) {
    const fog=overlay?.fog;
    if(this.source!=="live" || !fog || overlay.sequence!==this.savedOverlayContext?.checkpointSequence)return null;
    const key=JSON.stringify([overlay.campaign,overlay.sessionId,overlay.sequence,overlay.savedAt,overlay.region,overlay.layerId,
      fog.url,fog.minX,fog.maxX,fog.minZ,fog.maxZ]);
    if(this.fogReveal?.key!==key)this.fogReveal=newFogReveal(key,fog);
    const reveal=this.fogReveal;
    if(!reveal)return null;
    const additions=[];
    for(const member of this.members){
      if(this.memberFloors.get(member.id)!==this.focusFloor || !finite(member.y) || !inside(member,reveal.bounds))continue;
      const {x,z}=member, {bounds,step,rows,cols}=reveal;
      const col=fogRevealCell(x,bounds.minX,step,cols), row=fogRevealCell(z,bounds.minZ,step,rows);
      const index=row*cols+col;
      if(reveal.used[index])continue;
      reveal.used[index]=1;reveal.count++;
      reveal.points[index*2]=x;reveal.points[index*2+1]=z;
      additions.push(index);
    }
    return {reveal,additions};
  }

  drawSavedFog(ctx, img, fog, layer, view) {
    const top=project({x:fog.minX,z:fog.maxZ},view);
    const bottom=project({x:fog.maxX,z:fog.minZ},view);
    const start=project({x:layer.bounds.minX,z:layer.bounds.maxZ},view);
    const end=project({x:layer.bounds.maxX,z:layer.bounds.minZ},view);
    const x=Math.max(0,top.x,start.x), y=Math.max(0,top.y,start.y);
    const w=Math.min(view.w,bottom.x,end.x)-x, h=Math.min(view.h,bottom.y,end.y)-y;
    if(w<=0 || h<=0)return;
    const sx=img.naturalWidth/(bottom.x-top.x), sy=img.naturalHeight/(bottom.y-top.y);
    ctx.drawImage(img,(x-top.x)*sx,(y-top.y)*sy,w*sx,h*sy,x,y,w,h);
  }

  paintFog(pane, layer, overlay) {
    const activity=this.recordFogReveal(overlay);
    const fog=this.showSavedFog && pane.drawn && overlay?.fog;
    const url=savedFogUrl(fog), image=url && this.imageAt(url);
    const {fogCanvas:canvas,fogCtx:ctx,tile:view,raster}=pane;
    if(!image?.complete || !image.naturalWidth || !image.naturalHeight){
      if(pane.fogDrawn){
        canvas.style.display="none";
        canvas.width=canvas.height=0;
      }
      pane.fogView=null;pane.fogDrawn=false;pane.liveFog=false;
      return;
    }
    const reveal=activity?.reveal || null;
    const repaint=pane.fogView!==view || pane.fogImage!==image || pane.fogDefinition!==fog || pane.fogReveal!==reveal;
    if(repaint){
      if(canvas.width!==raster.width)canvas.width=raster.width;
      if(canvas.height!==raster.height)canvas.height=raster.height;
      for(const key of ["width","height","left","top"])canvas.style[key]=raster.style[key];
      ctx.setTransform(view.dpr,0,0,view.dpr,0,0);
      ctx.clearRect(0,0,view.w,view.h);
      this.drawSavedFog(ctx,image,fog,layer,view);
      if(reveal?.count)drawFogReveals(ctx,view,reveal);
      pane.fogView=view;pane.fogImage=image;pane.fogDefinition=fog;pane.fogReveal=reveal;
    }else if(activity?.additions.length){
      drawFogReveals(ctx,view,reveal,activity.additions);
    }
    if(!pane.fogDrawn)canvas.style.display="block";
    pane.fogDrawn=true;pane.liveFog=Boolean(reveal?.count);
  }

  pinAt(event) {
    const pane=this.pane;
    if(!pane.pins.size)return null;
    const available=this.displayedMarkers();
    if(!available.length)return null;
    const world=pane.camera.node.getBoundingClientRect();
    let closest=null, distance=PIN_RADIUS;
    for(const entry of pane.pins.values()){
      const delta=Math.hypot(event.clientX-world.left-entry.x,event.clientY-world.top-entry.y);
      if(delta<=distance && entry.pin.members.every(pin=>available.includes(pin))){closest=entry;distance=delta;}
    }
    return closest;
  }

  activatePin(entry) {
    const available=this.displayedMarkers();
    if(!entry.pin.members.every(pin=>available.includes(pin)))return;
    if(entry.pin.ids.length>1)this.onPinCluster?.([...entry.pin.ids]);
    else this.onPinSelect?.(entry.pin.anchor.id);
  }

  hoverPin(entry) {
    const pane=this.pane;
    if((pane.hoveredPin || null)===entry)return;
    if(pane.hoveredPin)delete pane.hoveredPin.node.dataset.hovered;
    pane.hoveredPin=entry;
    if(entry)entry.node.dataset.hovered="true";
    this.layoutPinLabels(pane);
    this.queue();
  }

  createPin(pane) {
    const node=mapElement("button","motion-map-pin");
    node.type="button";
    const symbol=mapElement("span","motion-map-pin-symbol"), label=mapElement("span","motion-map-pin-label");
    symbol.setAttribute("aria-hidden","true");label.setAttribute("aria-hidden","true");
    const entry={node,symbol,label};
    node.onclick=()=>this.activatePin(entry);
    node.addEventListener("focus",()=>{pane.focusedPin=entry;this.layoutPinLabels(pane);this.queue();});
    node.addEventListener("blur",()=>{
      if(pane.focusedPin===entry){pane.focusedPin=null;this.layoutPinLabels(pane);this.queue();}
    });
    node.append(symbol,label);pane.pinLayer.append(node);
    return entry;
  }

  paintSavedPins(pane, markers, reset) {
    const {scale,center,pinPreferences}=this;
    const regroup=pane.pinSource!==markers || pane.pinScale!==scale || pane.pinPreferences!==pinPreferences;
    if(regroup){
      const visible=markers.filter(pin=>pinPreferences[MARKER_CATEGORIES[pin.type]]);
      pane.pinGroups=clusterSavedMarkers(visible,scale,pinPreferences.selectedId);
      pane.pinSource=markers;pane.pinScale=scale;pane.pinPreferences=pinPreferences;
    }
    if(!pane.pinGroups.length && !pane.pins.size)return;
    const previous=pane.pinView;
    if(!regroup && !reset && previous &&
       Math.max(Math.abs(previous.x-center.x),Math.abs(previous.z-center.z))*scale<PIN_LAYOUT_PAD/2){
      const last=pane.pinLayout;
      if(!last || last.x!==center.x || last.z!==center.z || last.obstructions!==pane.obstructions || last.focus!==pane.focusRects)
        this.layoutPinLabels(pane);
      return;
    }
    const view=this;
    pane.pinView={...center};
    const kept=new Set();
    for(const pin of pane.pinGroups){
      const point=project(pin.anchor,view);
      if(point.x < -PIN_LAYOUT_PAD || point.x > view.w+PIN_LAYOUT_PAD ||
         point.y < -PIN_LAYOUT_PAD || point.y > view.h+PIN_LAYOUT_PAD)continue;
      const cluster=pin.ids.length>1, key=pin.ids.join("|");
      const entry=pane.pins.get(key) || this.createPin(pane);
      const selected=pin.anchor.id===pinPreferences.selectedId;
      const kind=cluster ? "cluster" : pin.anchor.type;
      const type=MARKER_LABELS[pin.anchor.type];
      entry.pin=pin;entry.selected=selected;
      entry.x=(pin.anchor.x-pane.origin.x)*scale;entry.y=(pane.origin.z-pin.anchor.z)*scale;
      entry.node.style.left=entry.x+"px";entry.node.style.top=entry.y+"px";
      entry.node.dataset.kind=kind;
      entry.node.dataset.hasQuest=String(pin.members.some(marker=>marker.type==="quest"));
      entry.node.dataset.hasWaypoint=String(pin.members.some(marker=>marker.type==="waypoint"));
      entry.node.setAttribute("aria-pressed",String(selected));
      const markerName=`${type}: ${markerDisplayLabel(pin.anchor)}`;
      entry.node.setAttribute("aria-label",cluster ? `${pin.ids.length} map markers${selected ? `, ${markerName}` : ""}` : markerName);
      entry.symbol.textContent=cluster ? String(pin.ids.length) : "";
      pane.pins.set(key,entry);kept.add(key);
    }
    for(const [key,entry] of pane.pins){
      if(kept.has(key))continue;
      if(pane.hoveredPin===entry)pane.hoveredPin=null;
      if(pane.focusedPin===entry)pane.focusedPin=null;
      entry.node.remove();pane.pins.delete(key);
    }
    this.layoutPinLabels(pane);
  }

  layoutPinLabels(pane) {
    if(!pane.pinView || !pane.pins.size)return;
    const view=this;
    pane.pinLayout={...this.center,obstructions:pane.obstructions,focus:pane.focusRects};
    const ordered=[...pane.pins.values()];
    for(const entry of ordered){
      entry.point=project(entry.pin.anchor,view);
      entry.node.tabIndex=entry.selected && insidePinView(entry.point,view) ? 0 : -1;
    }
    const priorities=entry=>entry.selected ? 0 : entry===pane.hoveredPin || entry===pane.focusedPin ? 1 :
      2+markerPriority(entry.pin.anchor.type);
    const proximity=entry=>Math.hypot(entry.point.x-view.w/2,entry.point.y-view.h/2)-(entry.autoNamed ? 18 : 0);
    ordered.sort((a,b)=>priorities(a)-priorities(b) || proximity(a)-proximity(b) ||
      a.pin.anchor.id.localeCompare(b.pin.anchor.id));
    const area=view.w*view.h;
    const visible=ordered.filter(entry=>insidePinView(entry.point,view));
    const count=visible.reduce((sum,entry)=>sum+entry.pin.ids.length,0);
    const sparse=count<=Math.max(2,Math.ceil(area/58000));
    const overview=view.scale<5, detailed=view.scale>=12;
    let budget=Math.max(1,Math.min(overview ? 2 : detailed ? 8 : 4,Math.round(area/(detailed ? 52000 : 80000))));
    const labelBudget={quest:detailed ? budget : Math.min(budget,area>=220000 ? 2 : 1),
      waypoint:Math.min(budget,2),location:detailed ? budget : sparse ? Math.min(budget,overview ? 1 : 3) : 0};
    const symbols=ordered.map(entry=>({entry,x:entry.point.x-PIN_RADIUS,y:entry.point.y-PIN_RADIUS,w:2*PIN_RADIUS,h:2*PIN_RADIUS}));
    const obstacles=[...pane.obstructions,...pane.focusRects];
    if(!pane.pinFont){
      const style=window.getComputedStyle?.(ordered[0].label);
      pane.pinFont=`${style?.fontWeight || 600} ${style?.fontSize || "13px"} ${style?.fontFamily || "Georgia, serif"}`;
    }
    pane.ctx.save();
    pane.ctx.font=pane.pinFont;
    const gap=PIN_RADIUS+2,h=PIN_LABEL_HEIGHT;
    for(const entry of ordered){
      const priority=priorities(entry), cluster=entry.pin.ids.length>1;
      const {type}=entry.pin.anchor;
      const automatic=priority>=2;
      const named=!automatic || (!cluster && insidePinView(entry.point,view) && budget>0 && labelBudget[type]>0);
      if(!named){entry.label.hidden=true;entry.autoNamed=false;entry.labelBox=null;continue;}
      const text=cluster && !entry.selected ? `${entry.pin.ids.length} map markers` : markerDisplayLabel(entry.pin.anchor);
      const {x,y}=entry.point;
      const w=Math.min(view.w-8,220,Math.ceil(pane.ctx.measureText(text).width)+16);
      const place=(width,offset)=>{
        const left=clamp(x-width/2,4,view.w-width-4), top=clamp(y-h/2,4,view.h-h-4);
        const candidates=[{x:left,y:y-offset-h},{x:x+offset,y:top},{x:x-width-offset,y:top},{x:left,y:y+offset}];
        const preferred=entry.labelSide;
        const sides=[...new Set([preferred,0,1,2,3])];
        for(const side of sides){
          if(side===undefined)continue;
          const rect={...candidates[side],w:width,h};
          if(rect.x>=4 && rect.x+width<=view.w-4 && rect.y>=4 && rect.y+h<=view.h-4 &&
             !obstacles.some(box=>overlaps(rect,box)) && !symbols.some(box=>box.entry!==entry && overlaps(rect,box)))return {...rect,side};
        }
        return null;
      };
      const spot=w>0 && (place(w,gap) || (!automatic && (place(w,gap+18) || (w>96 && place(96,gap+18)))));
      entry.label.hidden=!spot;
      entry.labelBox=spot && {x:spot.x-x,y:spot.y-y,w:spot.w,h};
      if(automatic)entry.autoNamed=Boolean(spot);
      if(!spot)continue;
      if(automatic){budget--;labelBudget[type]--;}
      entry.labelSide=spot.side;
      entry.label.textContent=text;
      entry.label.style.left=(spot.x-x+PIN_RADIUS)+"px";
      entry.label.style.top=(spot.y-y+PIN_RADIUS)+"px";
      entry.label.style.width=spot.w+"px";
      obstacles.push({x:spot.x-3,y:spot.y-3,w:spot.w+6,h:h+6});
    }
    pane.ctx.restore();
  }

  visibleMembers() {
    if(!this.hasPosition)return [];
    if(this.active)return this.members.filter(member=>this.memberFloors.get(member.id)?.id===this.active.id);
    if(!this.layers.length)return this.members;
    return this.ambiguousFloor ? [] : this.members.filter(member=>member.id===this.focus.id);
  }

  draw() {
    if (this.suspended || !this.focus || document.hidden) return;
    const r=this.canvas.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const selected=this.selectLayer();
    const artwork=selected?.artwork;
    if(this.w!==r.width || this.h!==r.height || this.left!==r.left || this.top!==r.top)this.obstructionDirty=true;
    this.left=r.left;this.top=r.top;
    this.w=r.width;
    this.h=r.height;
    if (selected && this.zoomLayer!==selected.id) {
      this.zoomLayer=selected.id;
      const b=selected.bounds;
      // Frame small indoor rooms in full. A large floor should still show nearby landmarks.
      const anchor=this.inspection ? this.center : this.focus;
      if (selected.building && located(anchor) && Math.max(b.maxX-b.minX,b.maxZ-b.minZ)<=110) {
        const width=2*Math.max(anchor.x-b.minX,b.maxX-anchor.x,1);
        const height=2*Math.max(anchor.z-b.minZ,b.maxZ-anchor.z,1);
        this.scale=clamp(Math.min((this.w-50)/width,(this.h-85)/height),1,32);
      } else {
        this.scale=clamp(Math.min(this.w,this.h)/70,3,14);
      }
    }
    const overlay=this.inspection ? null : this.availableSavedOverlay();
    this.setImageSources(atlasImageUrl(artwork),savedFogUrl(overlay?.fog));
    const {quests,locations,waypoints,selectedId}=this.pinPreferences;
    const markers=quests || locations || waypoints || selectedId ?
      this.displayedMarkers() : NO_MARKERS;
    if(selectedId && !markers.some(marker=>marker.id===selectedId)){
      this.pinPreferences={...this.pinPreferences,selectedId:null};
    }
    const pane=this.pane;
    if(pane.scaleBar.hidden===this.hasPosition){
      pane.scaleBar.hidden=!this.hasPosition;
      this.obstructionDirty=true;
    }
    if(pane.barScale!==this.scale){
      const metres=gridStep(this.scale);
      pane.scaleBar.textContent=metres+" m";pane.scaleBar.style.width=(metres*this.scale)+"px";
      pane.barScale=this.scale;this.obstructionDirty=true;
    }
    this.measureObstructions(r);
    this.paintPane(pane,artwork,overlay,markers);
    this.detailImages.request(pane.detailFiles || NO_DETAIL_TILES,pane.detailMilestones,selected,this.campaign);
    this.snapCamera=false;this.snapScene=false;
    const {drawn,fogDrawn,liveFog,artLoading}=pane;
    const note=document.getElementById("map-note");
    let message="";
    if (!located(this.focus)) message="No position recorded for this character.";
    else if (!this.region) message="No area recorded for this character.";
    else if (this.ambiguousFloor) message="This character’s floor is uncertain.";
    else if (this.inspection) message=`Inspecting ${selected.name}. Use Follow to return to the party.`;
    else if (selected && this.manualLayer && selected.id!==this.focusFloor?.id) message="Selected character is on another floor.";
    else if (selected && this.pinPreferences.quests && finite(this.focus.y)) {
      const quest=this.availableDestinations().find(row=>row.type==="quest" && row.otherFloor && row.y!==this.focus.y &&
        withinFootprint(row,selected.artwork) && insidePinView(project(row,this),this));
      if(quest)message=`Quest ${quest.y>this.focus.y ? "above" : "below"} · ${markerDisplayLabel(quest)}`;
    }
    if(note.textContent!==message)note.textContent=message;
    if(note.hidden!==!message)note.hidden=!message;
    let mapType="Map position unavailable";
    if(this.hasPosition)mapType=artLoading ? "Loading map" : "Position grid · BG3 artwork unavailable";
    if(this.hasPosition && !artLoading && this.preparation==="preparing")mapType="Preparing this area’s map…";
    if(this.hasPosition && !artLoading && this.preparation==="unavailable")mapType="Map preparation failed · Showing positions";
    if(drawn)mapType=liveFog ? "BG3 artwork · saved fog + live party" :
      fogDrawn ? "BG3 artwork · last saved exploration" : "BG3 artwork · fog off";
    const source=drawn ? artwork.kind : "";
    const stage=this.canvas.parentElement;
    if(stage.dataset.mapSource!==source)stage.dataset.mapSource=source;
    const badge=document.getElementById("map-type");
    if(badge.textContent!==mapType)badge.textContent=mapType;
    this.onPartyViewChange?.();
  }

  createPane() {
    const node=mapElement("div","motion-map-pane"), world=mapElement("div","motion-map-world");
    const raster=mapElement("canvas","motion-map-raster"), scaleBar=mapElement("span","motion-map-scale");
    const fogCanvas=mapElement("canvas","motion-map-raster motion-map-fog");
    const pinLayer=mapElement("div","motion-map-pins");
    raster.setAttribute("aria-hidden","true");fogCanvas.setAttribute("aria-hidden","true");scaleBar.setAttribute("aria-hidden","true");
    fogCanvas.style.display="none";fogCanvas.width=fogCanvas.height=0;
    world.append(raster,fogCanvas,pinLayer);node.append(world,scaleBar);this.canvas.before(node);
    return {node,camera:{node:world},raster,ctx:raster.getContext("2d"),fogCanvas,fogCtx:fogCanvas.getContext("2d"),actors:new Map(),
      pins:new Map(),pinLayer,scaleBar,obstructions:[],focusRects:[]};
  }

  paintPane(pane,layer,overlay,markers) {
    const scale=this.scale, center=this.center, dpr=Math.min(window.devicePixelRatio || 1,2);
    const sceneKey=[this.session,this.region,layer?.id,this.w,this.h,scale,dpr].join("|");
    const distant=pane.origin && Math.max(Math.abs(pane.origin.x-center.x),Math.abs(pane.origin.z-center.z))*scale>Math.max(2048,2*this.w);
    const reset=pane.sceneKey!==sceneKey || this.snapScene || (distant && !(this.follow && this.transitions.has(this.focus.id)));
    const cameraMs=this.follow && !this.snapCamera && !reset ? this.transitions.get(this.focus.id) || 0 : 0;
    if(reset){pane.sceneKey=sceneKey;pane.origin={...center};}
    const key=[sceneKey,this.revision].join("|");
    const pad=clamp(Math.ceil(Math.min(this.w,this.h)*.10),40,96);
    const tile=pane.tile;
    const contained=tile && Math.abs(tile.center.x-center.x)*scale+this.w/2<=tile.w/2-4 &&
      Math.abs(tile.center.z-center.z)*scale+this.h/2<=tile.h/2-4;
    if(reset || key!==pane.rasterKey || !contained){
      // Repaint in place when newly decoded art leaves the current view covered.
      let view=tile;
      if(reset || !contained){
        // Cover the displayed and incoming camera positions throughout the transition.
        const from=cameraMs ? this.displayCenter() : center;
        const dx=center.x-from.x, dz=center.z-from.z;
        view={ctx:pane.ctx,scale,dpr,center:{x:(from.x+center.x)/2,z:(from.z+center.z)/2},
          w:rasterExtent(this.w,pad,Math.abs(dx)*scale),h:rasterExtent(this.h,pad,Math.abs(dz)*scale)};
        const raster=pane.raster, pw=Math.ceil(view.w*dpr), ph=Math.ceil(view.h*dpr);
        if(raster.width!==pw)raster.width=pw;
        if(raster.height!==ph)raster.height=ph;
        raster.style.width=view.w+"px";raster.style.height=view.h+"px";
        raster.style.left=((view.center.x-pane.origin.x)*scale-view.w/2)+"px";
        raster.style.top=((pane.origin.z-view.center.z)*scale-view.h/2)+"px";
      }
      view.ctx.setTransform(dpr,0,0,dpr,0,0);
      view.ctx.fillStyle=MAP_GROUND;view.ctx.fillRect(0,0,view.w,view.h);
      pane.artLoading=false;
      if(!layer){pane.detailFiles=NO_DETAIL_TILES;pane.detailMilestones=NO_DETAIL_TILES;}
      pane.drawn=Boolean(layer && this.drawImage(layer,view,pane));
      if(this.hasPosition && !pane.drawn)this.drawGrid(view,pad);
      pane.tile=view;pane.rasterKey=key;
    }
    this.paintFog(pane,layer,overlay);
    moveLayer(pane.camera,(pane.origin.x-center.x)*scale,(center.z-pane.origin.z)*scale,cameraMs,reset || this.snapCamera);
    this.updateActors(pane,reset);
    this.paintSavedPins(pane,markers,reset);
  }

  drawGrid(view,pad) {
    const ctx=view.ctx;
    const step=gridStep(view.scale), margin=pad+8;
    const left=view.center.x-view.w/(2*view.scale), right=view.center.x+view.w/(2*view.scale);
    const bottom=view.center.z-view.h/(2*view.scale), top=view.center.z+view.h/(2*view.scale);
    ctx.font="10px Consolas, monospace";ctx.lineWidth=1;
    ctx.strokeStyle="#72836d58";
    ctx.fillStyle="#9daa96a8";
    ctx.beginPath();
    for (let x=Math.ceil(left/step)*step; x<=right; x+=step) {
      const pos=project({x,z:0},view).x;
      ctx.moveTo(pos,0);ctx.lineTo(pos,view.h);
      if (pos>pad+40 && pos<view.w-pad-70) ctx.fillText(String(+x.toFixed(1)),pos+4,view.h-pad-6);
    }
    for (let z=Math.ceil(bottom/step)*step; z<=top; z+=step) {
      const pos=project({x:0,z},view).y;
      ctx.moveTo(0,pos);ctx.lineTo(view.w,pos);
      if (pos>pad+50 && pos<view.h-pad-46) ctx.fillText(String(+z.toFixed(1)),margin,pos-4);
    }
    ctx.stroke();
  }

  updateActors(pane,reset) {
    const visible=new Set(), focusRects=[];
    for(const member of this.visibleMembers()){
      const p=this.screen(member), selected=member.id===this.focus.id;
      if(p.x< -96 || p.y< -96 || p.x>this.w+96 || p.y>this.h+96)continue;
      visible.add(member.id);
      let actor=pane.actors.get(member.id);
      if(!actor){
        const node=mapElement("span","motion-map-actor"), label=mapElement("span","motion-map-name");
        node.setAttribute("aria-hidden","true");node.dataset.id=member.id;node.append(label);pane.camera.node.append(node);
        actor={node,label};pane.actors.set(member.id,actor);
      }
      if(actor.selected!==selected){
        actor.node.classList.toggle("selected",selected);actor.selected=selected;
        if(selected){
          this.focusLabels.set(actor.label,actor);this.observer.observe(actor.label,{box:"border-box"});
          actor.plateSize=null;
        }else if(this.focusLabels.delete(actor.label))this.observer.unobserve(actor.label);
      }
      if(selected){
        focusRects.push({x:p.x-FOCUS_RADIUS,y:p.y-FOCUS_RADIUS,w:2*FOCUS_RADIUS,h:2*FOCUS_RADIUS});
        const plate=this.placeFocusLabel(pane,actor,p,member.name || "Selected character");
        if(plate)focusRects.push(plate);
      }
      moveLayer(actor,(member.x-pane.origin.x)*this.scale,(pane.origin.z-member.z)*this.scale,
        this.transitions.get(member.id) || 0,reset || this.snapCamera);
    }
    for(const [id,actor] of pane.actors){
      if(visible.has(id))continue;
      if(this.focusLabels.delete(actor.label))this.observer.unobserve(actor.label);
      actor.node.remove();pane.actors.delete(id);
    }
    if(!sameRects(pane.focusRects,focusRects))pane.focusRects=focusRects;
  }

  placeFocusLabel(pane,actor,point,name) {
    // CSS rounds fractional pixels when serializing. Compare a stable width so a
    // stationary label doesn't force a fresh measurement on every map update.
    const {label}=actor, maxWidth=Math.max(0,Math.floor(this.w-8))+"px";
    if(label.textContent!==name || label.style.maxWidth!==maxWidth){
      label.textContent=name;label.style.maxWidth=maxWidth;actor.plateSize=null;
    }
    const {width:w,height:h}=actor.plateSize ??= label.getBoundingClientRect();
    const {x,y}=point, gap=FOCUS_RADIUS+5;
    const left=clamp(x-w/2,4,this.w-w-4), top=clamp(y-h/2,4,this.h-h-4);
    const candidates=[{x:left,y:y-gap-h},{x:left,y:y+gap},{x:x+gap,y:top},{x:x-gap-w,y:top}];
    const onMap=x>=-FOCUS_RADIUS && x<=this.w+FOCUS_RADIUS && y>=-FOCUS_RADIUS && y<=this.h+FOCUS_RADIUS;
    const plate=onMap && w>0 && h>0 && candidates.map(point=>({...point,w,h})).find(box=>
      box.x>=4 && box.x+w<=this.w-4 && box.y>=4 && box.y+h<=this.h-4 && !pane.obstructions.some(control=>overlaps(box,control)));
    const visibility=plate ? "" : "hidden";
    if(label.style.visibility!==visibility)label.style.visibility=visibility;
    if(!plate)return null;
    const offsetX=(plate.x-x)+"px", offsetY=(plate.y-y)+"px";
    if(label.style.left!==offsetX)label.style.left=offsetX;
    if(label.style.top!==offsetY)label.style.top=offsetY;
    return plate;
  }
}
