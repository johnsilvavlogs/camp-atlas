import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {registerHooks} from "node:module";
import test from "node:test";
import {runInNewContext} from "node:vm";

const actor="deadcafe-0000-4000-8000-000000000018";
const storedMember="camp-atlas-after-pair";
const storedDestination="camp-atlas-after-pair-section";
const tick=()=>new Promise(resolve=>setImmediate(resolve));

function browserNode() {
  const handlers=new Map(),attributes=new Map();
  return {
    isConnected:true, hidden:false, dataset:{}, textContent:"", value:"", disabled:false, children:[], attributeWrites:0,
    classList:{add(){},remove(){}},
    addEventListener(type,callback){handlers.set(type,callback);},
    setAttribute(key,value){attributes.set(key,value);this.attributeWrites++;},
    getAttribute(name){return attributes.get(name) ?? null;},
    removeAttribute(name){attributes.delete(name);},
    append(...nodes){this.children.push(...nodes);},replaceChildren(...nodes){this.children=nodes;},
    focus(){document.activeElement=this;},
    contains(node){return node===this;},
    closest(selector){return selector==="[hidden]" && this.hidden ? this : null;},
    querySelector(selector){
      if(!selector.startsWith("."))return null;
      return this.children.find(child=>child.className?.split(" ").includes(selector.slice(1))) ||
        this.children.map(child=>child.querySelector(selector)).find(Boolean) || null;
    },
    fire(type,props={}){
      const event={button:0,target:this,...props,preventDefault(){this.defaultPrevented=true;}};
      handlers.get(type)?.(event);this["on"+type]?.(event);
      return event;
    },
  };
}

test("Atlas navigation runs the existing map under visible details and preserves owned fullscreen boundaries",async t=>{
  const log={assets:[],sheets:0,detailRefreshes:0,hide:0,frames:0,suspensions:0,obstructions:[],requests:0,exits:0,statusRequests:[],reloads:0};
  const nodes=new Map();
  const byId=id=>{if(!nodes.has(id)){const node=browserNode();node.id=id;nodes.set(id,node);}return nodes.get(id);};
  byId("map-marker-finder").hidden=true;
  const body=browserNode(),root=browserNode();
  const compact=Object.assign(browserNode(),{matches:false});
  const window=Object.assign(browserNode(),{setTimeout(){return 0;},matchMedia:()=>compact});
  const doc=Object.assign(browserNode(),{body,documentElement:root,getElementById:byId,head:{append(){}},
    createElement:()=>browserNode(),querySelector:()=>null,fullscreenEnabled:true,fullscreenElement:null});
  root.requestFullscreen=async()=>{log.requests++;doc.fullscreenElement=root;doc.fire("fullscreenchange");};
  doc.exitFullscreen=async()=>{log.exits++;doc.fullscreenElement=null;doc.fire("fullscreenchange");};
  let timer=null,now=1000;
  const ally={id:"deadcafe-0000-4000-8000-000000000019",name:"Wyll",region:"TEST",x:50,y:6,z:0};
  const frame={sessionId:"fixture",sequence:1,focusId:actor,region:"TEST",party:[{id:actor,name:"Ari",region:"TEST",x:0,y:0,z:0},ally]};
  const checkpoint={sequence:2,savedAt:"2026-12-07T01:00:00Z"};
  const overlay={...checkpoint,campaign:"fixture",sessionId:"fixture",layerId:"floor",
    markers:[{id:"gate",type:"quest",label:"Gate",x:1,z:2}]};
  let state={source:"live",campaign:"fixture",viewerVersion:3,snapshot:frame,savedCheckpoint:checkpoint};
  const data={
    "./map.js": `export class PartyMap {
      constructor(){globalThis.atlasTestMap=this;}
      setSavedOverlay(overlay){this.savedOverlay=overlay;} queue(){} suspend(){atlasTestLog.suspensions++;}
      setObstruction(node){atlasTestLog.obstructions.push(node?.id || null);}
      update(frame,focus){this.focus=focus;this.hasPosition=true;atlasTestLog.frames++;this.onPartyViewChange?.();}
      availableSavedOverlay(){return this.savedOverlay;}
      availableSavedMarkers(){return this.savedOverlay?.markers;}
      recenter(){atlasTestLog.recentered=true;} setPinPreferences(value){this.pins=value;} centerOnPin(marker){atlasTestLog.centered=marker.id;return true;}
      }
      const lower={id:"lower",name:"Lower floor",building:true},upper={id:"upper",name:"Upper floor",building:true};
      export function memberMapArea(_manifest,_frame,member){return {region:"TEST",layer:member.y<5 ? lower : upper};}`,
    "./sheet.js": `export class CharacterSheet {
      placeSummary(host,vitals){atlasTestLog.summaryHost=host?.id || null;atlasTestLog.vitalsHost=vitals?.id || null;}
      show(){this.key="sheet";atlasTestLog.sheets++;} hide(){this.key="";atlasTestLog.hide++;}
      refresh(){atlasTestLog.detailRefreshes++;} suspend(){}
      showMode(mode){atlasTestLog.mode=mode;} }
      export const artImage=()=>null,assetRevision=()=>0,portraitURL=()=>"",dismissNativeTooltip=()=>{};
      export async function loadGameAssets({view,signal}){atlasTestLog.assets.push({view,signal});
        return view==="map" || new Promise(resolve=>signal.addEventListener("abort",()=>resolve(false),{once:true}));}`,
    "./live-data.js": "export function createLiveReader(){return {read:atlasTestRead};}",
    "./party-edges.js": "export class PartyEdges{clear(){} update(){}}",
    "./roster.js": "export function renderPartyRoster(root,members,id,options){atlasTestLog.roster=options;}",
  };
  const current=new URL("http://localhost/");
  current.reload=()=>log.reloads++;
  const stored=new Map([[storedMember,actor],[storedDestination,"compare"]]);
  const sessionStorage={getItem:key=>stored.get(key) ?? null,removeItem:key=>stored.delete(key)};
  const setURL=(_state,_title,url)=>{current.href=new URL(url,current).href;};
  const clearNativeTimeout=globalThis.clearTimeout, nativeDateNow=Date.now;
  Date.now=()=>nativeDateNow()+now;
  t.after(()=>{Date.now=nativeDateNow;});
  window.setTimeout=(callback,delay)=>(timer={callback,delay});
  const runPoll=async()=>{
    assert.ok(timer,"a visible page should have a scheduled poll");
    const {callback,delay}=timer;timer=null;now+=delay;
    callback();await tick();
  };
  const reply=(status=200,data=state)=>({response:new Response(null,{status}),data});
  let readStatus=()=>reply();
  const globals={document:doc,window,location:current,sessionStorage,history:{replaceState:setURL,pushState:setURL},atlasTestLog:log,
    clearTimeout:handle=>{if(handle===timer)timer=null;else clearNativeTimeout(handle);},performance:{now:()=>now},
    atlasTestRead:(_url,{signal})=>{log.statusRequests.push(signal);return readStatus();},
    fetch:async url=>url==="/api/status" ? Response.json(state) : url.startsWith("/api/saved-map?") ?
      Response.json({campaign:"fixture",overlay}) : new Response(null,{status:404})};
  const former=Object.fromEntries(Object.keys(globals).map(key=>[key,Object.getOwnPropertyDescriptor(globalThis,key)]));
  Object.assign(globalThis,globals);
  t.after(()=>{
    for(const [key,value] of Object.entries(former)){
      if(value)Object.defineProperty(globalThis,key,value);else delete globalThis[key];
    }
    delete globalThis.atlasTestMap;
  });
  const hooks=registerHooks({resolve(specifier,context,next){
    if(context.parentURL?.includes("/web/app.js") && data[specifier]){
      return {url:"data:text/javascript,"+encodeURIComponent(data[specifier]),shortCircuit:true};
    }
    return next(specifier,context);
  }});
  t.after(()=>hooks.deregister());
  await import("./web/app.js?atlas-fixture");
  await tick();
  assert.equal(current.hash,"#map?character="+actor);
  assert.equal(stored.size,0);
  assert.equal(atlasTestMap.focus.id,actor);

  const partyToggle=byId("compact-party-toggle");
  compact.matches=true;compact.fire("change");
  assert.equal(partyToggle.getAttribute("aria-expanded"),"false");
  partyToggle.fire("click");
  assert.equal(partyToggle.getAttribute("aria-expanded"),"true");
  assert.equal(log.roster.showPlaceHeadings,true);
  log.roster.onSelect(actor);
  assert.equal(partyToggle.getAttribute("aria-expanded"),"false");
  assert.equal(doc.activeElement,partyToggle);
  assert.equal(current.hash,"#map?character="+actor);
  partyToggle.fire("click");
  byId("display").fire("keydown",{key:"Escape",target:partyToggle});
  assert.equal(partyToggle.getAttribute("aria-expanded"),"false");
  compact.matches=false;compact.fire("change");

  const foreign=browserNode();
  doc.fullscreenElement=foreign;
  byId("nav-atlas").fire("click");
  assert.equal(current.hash,"#atlas?character="+actor);
  assert.equal(body.dataset.view,"atlas");
  assert.equal(atlasTestMap.focus.id,actor);
  assert.equal(log.requests,0);
  assert.equal(log.sheets,0);
  assert.ok(log.assets.every(({view})=>view==="map"));

  const nav=byId("nav-atlas"), priorWrites=nav.attributeWrites;
  const move=async fields=>{
    const snapshot=state.snapshot;
    state={...state,snapshot:{...snapshot,sequence:snapshot.sequence+1,party:[{...snapshot.party[0],...fields},ally]}};
    await runPoll();
  };
  const hiddenCoordinates=byId("coordinates").textContent;
  await move({x:2});
  assert.equal(atlasTestMap.focus.x,2);
  assert.equal(byId("coordinates").textContent,hiddenCoordinates,"Atlas leaves the hidden standard-map text alone");
  assert.equal(nav.attributeWrites,priorWrites,"a stride should move the marker without rewriting the navigation");
  await move({y:6});
  assert.equal(byId("atlas-area-detail").textContent,"Upper floor");
  assert.ok(nav.attributeWrites>priorWrites,"a floor change refreshes the rest of the atlas");
  await move({name:"Nia"});
  assert.equal(byId("atlas-character").textContent,"Nia");

  const map=byId("map");
  byId("atlas-inventory").fire("click");
  assert.equal(body.dataset.atlasPanel,"inventory");
  assert.equal(log.mode,"backpack");
  assert.equal(byId("map-panel").hidden,false);
  assert.equal(byId("sheet-panel").hidden,false);
  const before={frames:log.frames,sheets:log.sheets,detailRefreshes:log.detailRefreshes};
  await move({x:3});
  assert.ok(log.frames>before.frames);
  assert.equal(log.sheets,before.sheets,"map motion should leave the selected character sheet intact");
  assert.ok(log.detailRefreshes>before.detailRefreshes,"the open sheet still checks for detail changes");
  assert.ok(log.assets.some(({view})=>view==="sheet"));
  byId("section-conditions").fire("click");
  assert.equal(byId("sheet-panel").dataset.page,"conditions");
  assert.equal(body.dataset.atlasPanel,"inventory");
  doc.querySelector=selector=>selector.startsWith("dialog") ? {} : null;
  assert.equal(doc.fire("keydown",{key:"Escape",target:map}).defaultPrevented,undefined);
  assert.equal(body.dataset.atlasPanel,"inventory");
  doc.querySelector=()=>null;
  assert.equal(doc.fire("keydown",{key:"Escape",target:map}).defaultPrevented,true);
  assert.equal(body.dataset.atlasPanel,"");
  assert.equal(doc.activeElement,byId("atlas-inventory"));
  assert.equal(byId("sheet-panel").hidden,true);
  assert.ok(log.hide);
  assert.ok(log.assets.find(({view})=>view==="sheet").signal.aborted);
  assert.deepEqual(log.obstructions,["sheet-panel",null]);
  assert.equal(doc.fire("keydown",{key:"Home",target:doc.activeElement}).defaultPrevented,true);
  assert.equal(log.recentered,true);
  assert.equal(doc.activeElement,map);
  doc.fire("keydown",{key:"Escape",target:map});
  assert.equal(current.hash,"#map?character="+actor);
  assert.equal(doc.fullscreenElement,foreign);
  assert.equal(log.exits,0);

  current.hash="#join="+"a".repeat(43)+"&view=map&character="+actor;window.fire("hashchange");
  assert.equal(current.hash,"#map?character="+actor,"a previously connected tab also drops the invitation");
  current.hash="#terrain?character="+actor;window.fire("hashchange");
  assert.equal(current.hash,"#map?character="+actor);
  assert.equal(atlasTestMap.focus.id,actor);
  doc.fullscreenElement=null;
  byId("nav-atlas").fire("click");await tick();
  assert.equal(log.requests,1);
  assert.equal(byId("atlas-fullscreen").getAttribute("aria-pressed"),"true");
  assert.equal(doc.fire("keydown",{key:"j",target:map,ctrlKey:true}).defaultPrevented,undefined);
  atlasTestMap.onPinCluster(["gate"]);
  assert.equal(body.dataset.atlasPanel,"markers");
  assert.equal(byId("map-marker-finder").hidden,false);
  atlasTestMap.onPinSelect("gate");
  assert.equal(byId("map-marker-finder").hidden,true);
  assert.equal(byId("map-marker-detail").hidden,false);
  const markerPosition=byId("map-marker-position").textContent;
  await move({x:7});
  assert.notEqual(byId("map-marker-position").textContent,markerPosition,"a selected marker keeps its current distance");
  byId("map-marker-center").fire("click");
  assert.equal(body.dataset.atlasPanel,"");
  assert.equal(log.centered,"gate");
  assert.equal(atlasTestMap.pins.selectedId,"gate");
  byId("atlas-back").fire("click");await tick();
  assert.equal(log.exits,1);
  assert.equal(body.dataset.view,undefined);

  current.hash="#sheet?character="+actor;
  window.fire("hashchange");await tick();
  assert.equal(log.summaryHost,"build-host");
  assert.equal(byId("build-host").hidden,false);
  assert.equal(log.vitalsHost,"vitals-host");
  byId("build-toggle").fire("click");
  assert.equal(byId("build-toggle").getAttribute("aria-expanded"),"true");
  byId("build-toggle").fire("click");
  assert.equal(byId("build-toggle").getAttribute("aria-expanded"),"false");
  current.hash="#sheet?character="+actor+"&section=spellbook";
  window.fire("hashchange");await tick();
  assert.equal(log.summaryHost,null);
  assert.equal(byId("build-host").hidden,true);

  const sheetPoll={frames:log.frames,sheets:log.sheets,writes:nav.attributeWrites};
  await move({x:10});
  assert.equal(log.frames,sheetPoll.frames,"the hidden map does no motion work on the sheet route");
  assert.equal(log.sheets,sheetPoll.sheets);
  assert.equal(nav.attributeWrites,sheetPoll.writes);
  assert.match(log.roster.locations.get(ally.id).label,/^40 m /);
  assert.equal(timer.delay,500);

  current.hash="#map?character="+actor;window.fire("hashchange");
  await runPoll();
  assert.equal(timer.delay,250,"visible recent movement keeps up with the game feed");
  const restWrites=nav.attributeWrites;
  now+=2200;readStatus=()=>reply(204);
  await runPoll();
  assert.equal(timer.delay,500,"resting live party returns to a lower polling rate");
  assert.equal(nav.attributeWrites,restWrites,"a confirmed unchanged reply preserves the rendered controls");

  let finish;
  readStatus=()=>new Promise(resolve=>{finish=resolve;});
  await runPoll();
  const requestCount=log.statusRequests.length,inFlight=log.statusRequests.at(-1);
  doc.hidden=true;doc.fire("visibilitychange");window.fire("pagehide");
  assert.equal(inFlight.aborted,true);
  assert.equal(timer,null);
  now+=6000;
  doc.hidden=false;doc.fire("visibilitychange");
  assert.equal(log.statusRequests.length,requestCount,"wait for page restoration before polling again");
  window.fire("pageshow",{persisted:true});
  assert.equal(byId("feed-status").textContent,"Disconnected","a restored page should not present an expired position as live");
  assert.equal(log.statusRequests.length,requestCount,"resume waits for the previous request to settle");
  finish(reply(200,{source:"waiting",snapshot:null}));
  await tick();
  assert.equal(timer.delay,0);
  readStatus=()=>reply(304);
  await runPoll();
  assert.equal(byId("feed-status").textContent,"Live");
  assert.equal(byId("coordinates").textContent,"X 10.0  Z 0.0");
  assert.equal(current.hash,"#map?character="+actor);

  window.fire("offline");
  assert.equal(byId("feed-status").textContent,"Disconnected");
  assert.equal(timer.delay,5000);
  const offlineRequests=log.statusRequests.length;
  window.fire("online");await tick();
  assert.equal(log.statusRequests.length,offlineRequests+1);
  assert.equal(byId("feed-status").textContent,"Live");

  readStatus=()=>{throw new TypeError("connection lost");};
  await runPoll();
  assert.equal(timer.delay,600);
  const offlineWrites=nav.attributeWrites;
  await runPoll();
  assert.equal(timer.delay,1200);
  assert.equal(nav.attributeWrites,offlineWrites);

  // A different player is tracked in the same campaign. Looking at the
  // host or one of his summons must not change the return destination.
  const pet={...ally,id:"deadcafe-0000-4000-8000-000000000020",name:"Wolf",ownerId:ally.id,x:74};
  const groups=[{id:actor,activeId:actor,members:[actor]},
    {id:ally.id,activeId:ally.id,members:[ally.id,pet.id]}];
  current.hash="#atlas?player="+ally.id;
  state={...state,source:"live",snapshot:{...frame,party:[frame.party[0],ally,pet],players:groups}};
  readStatus=()=>reply();
  await runPoll();window.fire("hashchange");await tick();
  assert.equal(atlasTestMap.focus.id,ally.id);
  assert.equal(byId("saved-map-fog").checked,true);
  byId("atlas-party").fire("click");
  assert.equal(log.roster.locations.get(pet.id).label,"24 m east of Wyll");
  log.roster.onSelect(actor);
  assert.equal(atlasTestMap.focus.id,actor);
  assert.equal(byId("follow-player").textContent,"Follow Wyll");
  byId("follow-player").fire("click");
  assert.equal(atlasTestMap.focus.id,ally.id);
  assert.equal(current.hash,"#atlas?player="+ally.id);
  state={...state,snapshot:{...state.snapshot,players:[groups[0],{...groups[1],activeId:pet.id}]}};
  await runPoll();
  assert.equal(atlasTestMap.focus.id,pet.id,"stationary controller changes update the map");
  assert.equal(log.roster.locations.get(pet.id).label,"24 m east of Wyll");
  state={...state,snapshot:{...state.snapshot,players:undefined}};
  await runPoll();
  assert.equal(atlasTestMap.focus.id,ally.id,"missing ownership falls back to my avatar");
  byId("atlas-party").fire("click");
  state={...state,source:"save"};readStatus=()=>reply();
  await runPoll();
  assert.equal(byId("feed-status").textContent,"Saved game");
  assert.equal(timer.delay,2000);
  state={...state,source:"lastSeen"};await runPoll();
  assert.equal(byId("feed-status").textContent,"Last seen");
  assert.equal(timer.delay,2000);
  state={...state,source:"waiting",snapshot:null};await runPoll();
  assert.equal(byId("feed-status").textContent,"Waiting for game");
  assert.equal(timer.delay,1500);
  readStatus=()=>reply(401,null);
  await runPoll();
  assert.equal(log.reloads,1);
  assert.equal(timer,null);
});

test("map markup exposes artwork and floor controls without alternate view switches or labels",()=>{
  const markup=readFileSync(new URL("./web/index.html",import.meta.url),"utf8");
  assert.match(markup,/<canvas id="map"/);
  assert.match(markup,/<select id="map-layer"/);
  assert.doesNotMatch(markup,/(?:#terrain|#compare|Side by side|Reconstructed terrain|map-switch|compare-labels|compare-caption)/i);
});

test("code-free joins scrub the invitation and preserve a chosen view without browser storage",async()=>{
  const source=readFileSync(new URL("./pair.js",import.meta.url),"utf8");
  const token="a".repeat(43);
  for(const [fragment,expected,automatic] of [
    ["#connect="+token+"&view=atlas&character="+actor.toUpperCase(),"#atlas?character="+actor,true],
    ["#join="+token+"&view=atlas","#atlas",false],
    ["#atlas?player="+actor.toUpperCase(),"#atlas?player="+actor,false],
    ["#atlas?player=bad","#atlas",false],
    ["#connect="+token+"&view=atlas&player="+actor,"#atlas?player="+actor,true],
    ["#sheet?character="+actor+"&section=conditions","#sheet?character="+actor+"&section=conditions",false],
    ["#map?character="+actor,"#map?character="+actor,false],
    ["#pair=123456&view=atlas","#atlas",false],
    ["#connect=malformed","#atlas",false],
  ]){
    const url=new URL("http://192.168.1.2:48744/"+fragment);
    const elements=new Map(),requests=[];
    const doc=Object.assign(browserNode(),{body:browserNode(),getElementById(id){
      if(!elements.has(id))elements.set(id,browserNode());
      return elements.get(id);
    }});
    let reloads=0;
    url.reload=()=>{reloads++;};
    runInNewContext(source,{location:url,URLSearchParams,AbortController,document:doc,window:browserNode(),
      history:{replaceState(_state,_title,path){url.href=new URL(path,url).href;}},
      setTimeout,clearTimeout,fetch:async(path,options)=>{
        assert.equal(path,"/connect");assert.equal(options.method,"POST");
        requests.push(Object.fromEntries(options.body));return {status:204};
      }});
    assert.equal(url.hash,expected);
    assert.equal(requests.length,automatic ? 1 : 0);
    if(!automatic)doc.getElementById("connect-action").fire("click");
    await tick();
    assert.deepEqual(requests,fragment.includes(token) ? [{action:"invite",invitation:token}] : [{action:"request"}]);
    assert.equal(reloads,1);
  }
});
