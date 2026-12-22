import {ScreenFollow, avatarKey} from "./screen-follow.js";
import {PartyMap, memberMapArea} from "./map.js";
import {CharacterSheet, artImage, assetRevision, dismissNativeTooltip, loadGameAssets, portraitURL} from "./sheet.js";

const byId = id => document.getElementById(id);
const knownRegions = {
  SCL_Main_A:"Shadow-Cursed Lands", WLD_Main_A:"Wilderness", CRE_Main_A:"Rosymorn Monastery Trail",
  CTY_Main_A:"Lower City", BGO_Main_A:"Rivington", TUT_Avernus_C:"Nautiloid"
};
const knownSubregions={HAV_Haven_SUB:"Last Light Inn",WYR_Rivington_SUB:"Rivington"};
const sourceNames={live:"Live",save:"Saved game",lastSeen:"Last seen",waiting:"Waiting for game",offline:"Disconnected"};
const present=v=>v!==undefined && v!==null && v!=="";
const num=v=>Number.isFinite(v);
const list=v=>Array.isArray(v) ? v : [];
const cls=p=>list(p.classes).filter(c=>c && c.name);
const who=p=>p.name || "Unnamed character";
const hpText=p=>num(p.hp) ? String(p.hp)+(num(p.maxHp) ? " / "+p.maxHp : "") : "—";
const titleCase=s=>String(s || "").replace(/([a-z])([A-Z])/g,"$1 $2").replace(/_/g," ").trim();
const requestedCampaign=new URLSearchParams(location.search).get("campaign");
const onDesktop=["127.0.0.1","localhost"].includes(location.hostname);
const memberIdPattern=/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i;
const mapViews=["map","atlas"];
const memberViews=[...mapViews,"sheet"];
const normalizeMapView=view=>view==="terrain" || view==="compare" ? "map" : view;
const sheetPages=["equipment","spellbook","conditions"];
const compactLayout=window.matchMedia?.("(max-width: 690px), (max-width: 1024px) and (orientation: portrait)");
const partyToggle=byId("compact-party-toggle");
const buildToggle=byId("build-toggle"),buildHost=byId("build-host");
const vitalsHost=byId("vitals-host");
buildToggle.onclick=()=>{
  const open=buildToggle.getAttribute("aria-expanded")!=="true";
  if(!open)dismissNativeTooltip(buildHost);
  buildToggle.setAttribute("aria-expanded",String(open));
};
const atlasPanels={party:"party-panel",markers:"map-marker-controls",inventory:"sheet-panel",spellbook:"sheet-panel"};
const atlasShortcuts={p:"party",j:"markers",i:"inventory",k:"spellbook"};
const screenFollow=new ScreenFollow();
function consumeInvitation(initial=false){
  const invitation=new URLSearchParams(location.hash.slice(1));
  const hasInvite=invitation.has("connect") || invitation.has("join") || invitation.has("pair");
  let afterPair=null, afterPairSection=null;
  if(initial)try {
    afterPair=sessionStorage.getItem("camp-atlas-after-pair");
    afterPairSection=sessionStorage.getItem("camp-atlas-after-pair-section");
  } catch { /* Some browsers disable storage. */ }
  const requestedView=normalizeMapView(hasInvite ? invitation.get("view") : afterPairSection);
  if(!hasInvite && !afterPair && !mapViews.includes(requestedView))return;
  const member=invitation.get("character") || invitation.get("sheet") || afterPair;
  const requestedSection=hasInvite ? invitation.get("section") : afterPairSection;
  const isMap=mapViews.includes(requestedView);
  const section=["equipment","backpack","conditions"].includes(requestedSection) ? requestedSection : "spellbook";
  try {
    sessionStorage.removeItem("camp-atlas-after-pair");
    sessionStorage.removeItem("camp-atlas-after-pair-section");
  } catch { /* A direct link still works. */ }
  const player=avatarKey(invitation.get("player")) || null;
  const target=member && memberIdPattern.test(member) ? memberLink(isMap ? requestedView : "sheet",member.toLowerCase(),isMap ? null : section,player) :
    memberLink(requestedView==="atlas" ? "atlas" : "map",null,null,player);
  history.replaceState(null,"",location.pathname+location.search+target);
}
consumeInvitation(true);
const stateURL="/api/status"+(requestedCampaign ? "?"+new URLSearchParams({campaign:requestedCampaign}) : "");
const manifest={regions:{}};
const map=new PartyMap(manifest, selectMember);
const fogPreference="camp-atlas-fog";
function setFog(enabled,save=false){
  byId("saved-map-fog").checked=enabled;
  byId("settings-fog").checked=enabled;
  map.setSavedOverlayVisibility?.({fog:enabled});
  if(save)try{localStorage.setItem(fogPreference,enabled ? "on" : "off");}catch{/* private tab */}
}
function loadFog(){
  try{return localStorage.getItem(fogPreference)!=="off";}catch{return true;}
}
setFog(loadFog());
window.addEventListener("storage",event=>{
  if(event.key===fogPreference || event.key===null)setFog(loadFog());
});
let characterSheet=null;
function sheetView(){
  if(!characterSheet){
    if(state.viewerVersion>=3)loadStyle("/repertoire.css");
    characterSheet=new CharacterSheet(byId("sheet-body"),updateConditionMessage);
  }
  return characterSheet;
}
const statusReader=import("./live-data.js").then(module=>module.createLiveReader(),()=>null);
const assetLoads={map:null,sheet:null},assetKeys={map:null,sheet:null},assetChecks={map:null,sheet:null};
let state={source:"waiting",snapshot:null,updatedAt:null};
let pinnedId=null, oldSession=null, rosterKey="", disconnected=false;
let lastAtlasCheck=-Infinity, group="party", campaignsKey="", statusError="";
let lastAtlasDocument="", atlasTag=null, readingAtlas=false, lastView=null;
let loadedMapRevision, nextAtlasAttempt=0;
let groupedRoster=null, partyRail=null, loadingRoster=false, rosterAttempt=-Infinity;
let overlay=null, overlayKey="", nextOverlayRead=0, overlayController=null, lastOverlayDate=null;
let currentRoute=routeView(), atlasPanel="", atlasSheetPage="equipment";
let atlasPanelOrigin=null, atlasOwnsFullscreen=false, atlasFullscreenPending=false;
let atlasObstruction=null;
let partyEdges=null;
map.onPartyViewChange=()=>{
  renderMapTracking();
  if(!partyEdges)return;
  if(group==="party" && !disconnected && !byId("map-panel").hidden)partyEdges.update(map);
  else partyEdges.clear();
};
import("./party-edges.js").then(({PartyEdges})=>{
  partyEdges=new PartyEdges(byId("map-stage"),selectMember,portraitURL);
  if(map.focus)map.queue();
}).catch(()=>{}); // The roster also works with older listeners.

function loadStyle(path){
  if(document.querySelector(`link[href="${path}"]`))return;
  const link=document.createElement("link");link.rel="stylesheet";link.href=path;document.head.append(link);
}

function loadPartyUI() {
  if(state.viewerVersion<3 || !state.viewerVersion || groupedRoster || loadingRoster || performance.now()-rosterAttempt<10000)return;
  loadingRoster=true;rosterAttempt=performance.now();
  loadStyle("/party.css");
  if(characterSheet)loadStyle("/repertoire.css");
  import("./roster.js").then(module=>{
    groupedRoster=module.renderPartyRoster;
    partyRail=module.renderPartyRail;
    render();
  })
    .catch(()=>{}).finally(()=>{loadingRoster=false;});
}

function refreshSavedMap() {
  const checkpoint=state.savedCheckpoint, slug=state.campaign, session=state.snapshot?.sessionId;
  const key=checkpoint && slug && session ? JSON.stringify([slug,session,checkpoint.sequence,checkpoint.savedAt,
    state.snapshot.party.map(member=>member.id).sort()]) : "";
  if(key!==overlayKey){
    overlayController?.abort();overlayController=null;overlayKey=key;nextOverlayRead=0;
    overlay=null;map.setSavedOverlay(null);
  }
  if(!key || overlayController || performance.now()<nextOverlayRead)return;
  const controller=new AbortController();overlayController=controller;
  const timer=setTimeout(()=>controller.abort(),4500);
  const url="/api/saved-map?"+new URLSearchParams({campaign:slug});
  fetch(url,{cache:"no-store",signal:controller.signal}).then(async response=>{
    if(response.status===401){location.reload();return;}
    if(!response.ok)return;
    const result=await response.json();
    if(overlayKey!==key || result.campaign!==slug)return;
    const candidate=result.overlay;
    overlay=candidate?.sessionId===session && candidate.sequence===checkpoint.sequence && candidate.savedAt===checkpoint.savedAt ? candidate : null;
    map.setSavedOverlay(overlay);render();
  }).catch(()=>{}).finally(()=>{
    clearTimeout(timer);
    if(overlayController===controller){overlayController=null;nextOverlayRead=performance.now()+(overlay ? 120000 : 15000);}
  });
}

function element(tag, className, value) {
  const el=document.createElement(tag);
  if (className) el.className=className;
  if (present(value)) el.textContent=String(value);
  return el;
}

function setText(id,value) {
  const el=byId(id), next=String(value ?? "");
  if (el.textContent!==next) el.textContent=next;
}

function playerName(id) {
  const avatar=state.snapshot?.party.find(member=>member.id===id);
  return avatar ? who(avatar) : "";
}

function chooseScreenPlayer(id) {
  if(!screenFollow.choose(id,state.snapshot))return;
  const chooser=byId("player-dialog");
  if(chooser.open)chooser.close();
  showGroup("party");
  map.recenter();
  if(routeView()==="atlas" && atlasPanel==="party")showAtlasPanel("");
  if(partyToggle.getAttribute("aria-expanded")==="true")closeCompactParty(true);
}

function openPlayerPicker() {
  const chooser=byId("player-dialog");
  if(chooser.open || !(screenFollow.split || screenFollow.anchor))return;
  const actors=state.snapshot.party;
  setText("player-help",screenFollow.split ?
    "This screen follows whoever you control, even when you switch to a companion." :
    "Waiting for a second controller. Your choice will resume when the party reconnects.");
  const buttons=screenFollow.groups.map(player=>{
    const avatar=actors.find(m=>m.id===player.id);
    if(!avatar)return null;
    const btn=element("button","player-option");
    btn.type="button";
    btn.setAttribute("aria-pressed",String(player.id===screenFollow.player));
    const portrait=artImage(portraitURL(avatar),"player-face");
    const text=element("span","player-info");
    const allies=labelDuplicates(actors.filter(m=>m.id!==player.id && player.members.includes(m.id)));
    text.append(element("strong","",who(avatar)),element("small","",
      allies.length ? allies.map(who).join(", ") : "Playing alone"));
    btn.append(portrait || element("span","player-face",who(avatar).slice(0,1)),text);
    btn.onclick=()=>{
      if(!screenFollow.groups.some(g=>g.id===player.id)){chooser.close();return;}
      chooseScreenPlayer(player.id);
    };
    return btn;
  }).filter(Boolean);
  byId("player-list").replaceChildren(...buttons);
  byId("player-game-default").hidden=!screenFollow.player;
  chooser.showModal();
  (buttons.find(b=>b.getAttribute("aria-pressed")==="true") || buttons[0] || byId("player-game-default")).focus();
}

byId("player-dismiss").onclick=()=>byId("player-dialog").close();
byId("player-game-default").onclick=()=>chooseScreenPlayer("");
byId("choose-player").onclick=openPlayerPicker;
byId("party-player").onclick=openPlayerPicker;

function updateScreenPlayer() {
  const name=playerName(screenFollow.anchor?.id);
  const available=screenFollow.split || Boolean(name);
  const button=byId("party-player");
  button.hidden=!available;
  byId("choose-player").hidden=!name;
  byId("settings-player").hidden=!available;
  if(available)setText("party-player",name ? "This screen · "+name : "Choose your player");
  if(!available && byId("player-dialog").open)byId("player-dialog").close();
}

function renderMapTracking() {
  if(!map.focus || byId("map-panel").hidden)return;
  const onFloor=!map.manualLayer || map.manualLayer===map.focusFloor?.id;
  const following=map.follow && map.hasPosition && !map.ambiguousFloor && onFloor;
  if(currentRoute!=="atlas"){
    setText("map-focus",map.source==="live" && !disconnected && following ? "Following "+who(map.focus) : who(map.focus));
    setText("coordinates",map.hasPosition ? "X "+map.focus.x.toFixed(1)+"  Z "+map.focus.z.toFixed(1) : "Position unavailable");
  }
  const button=byId("follow-player"), player=playerName(screenFollow.anchor?.id);
  const choose=screenFollow.split && !player;
  const pressed=String(!choose && group==="party" && !pinnedId && following);
  if(button.getAttribute("aria-pressed")!==pressed)button.setAttribute("aria-pressed",pressed);
  const text=choose ? "Choose player" : player ? (pressed==="true" ? "Following "+who(map.focus) : "Follow "+player) :
    pinnedId || group==="camp" ? "Follow active player" : "Follow player";
  setText("follow-player",text);
  if(button.title!==text)button.title=text;
}

const markerKinds={quest:"Quest",location:"Location",waypoint:"Waypoint"};
const markerDirections=["north","northeast","east","southeast","south","southwest","west","northwest"];
const markerSearchText=value=>String(value || "").normalize("NFKD").replace(/[\p{M}'’]/gu,"").toLocaleLowerCase();

function markerJournal(marker) {
  if(!marker || marker.type!=="quest")return [];
  const entries=list(marker.journal).filter(entry=>entry && (entry.title || entry.objective));
  if(entries.length)return entries;
  return marker.questTitle || marker.objective ? [{title:marker.questTitle,objective:marker.objective}] : [];
}

function markerBearing(marker,focus) {
  // Camp and interiors can occupy distant coordinates in the same level file.
  // A walking bearing between these disconnected maps is misleading.
  if(marker.otherFloor || !focus || ![marker.x,marker.z,focus.x,focus.z].every(num))return null;
  const dx=marker.x-focus.x,dz=marker.z-focus.z;
  return {distance:Math.hypot(dx,dz),direction:markerDirections[(Math.round(Math.atan2(dx,dz)*4/Math.PI)+8)%8]};
}

class MapMarkerFinder {
  constructor(map) {
    this.map=map;
    this.controls=byId("map-marker-controls");
    this.find=byId("map-marker-find");
    this.finder=byId("map-marker-finder");
    this.search=byId("map-marker-search");
    this.results=byId("map-marker-results");
    this.detail=byId("map-marker-detail");
    this.toggles={quest:byId("map-marker-quests"),location:byId("map-marker-locations"),waypoint:byId("map-marker-waypoints")};
    this.visibility={quest:true,location:true,waypoint:true};
    this.markers=new Map();this.resultNodes=new Map();
    this.selectedId=null;this.cluster=null;
    this.destinations=new Map();
    for(const [kind,button] of Object.entries(this.toggles))button.onclick=()=>{
      this.visibility[kind]=!this.visibility[kind];this.refresh();
    };
    this.find.onclick=()=>this.finder.hidden ? this.open(null,this.find) : this.close(true);
    byId("map-marker-close").onclick=()=>this.close(true);
    byId("map-marker-all").onclick=()=>{
      this.cluster=null;this.resultKey=null;this.renderResults();
      this.search.focus({preventScroll:true});
    };
    byId("map-marker-clear").onclick=()=>this.clear(true);
    byId("map-marker-center").onclick=()=>this.showOnMap();
    this.search.oninput=()=>this.renderResults();
    this.search.onkeydown=event=>{
      if(event.key!=="ArrowDown")return;
      event.preventDefault();this.results.querySelector("button")?.focus({preventScroll:true});
    };
    this.results.onkeydown=event=>this.moveResultFocus(event);
    document.addEventListener("pointerdown",event=>{
      if(!this.finder.hidden && !this.controls.contains(event.target))this.close();
    });
    document.addEventListener("keydown",event=>{
      if(routeView()==="atlas" || event.key!=="Escape" || event.defaultPrevented || !byId("map-panel").contains(event.target))return;
      if(!this.finder.hidden){
        event.preventDefault();this.close(true);
      }else if(this.selectedId){
        event.preventDefault();this.clear(true);
      }
    });
    map.onPinSelect=id=>{
      const onAtlas=routeView()==="atlas";
      if(onAtlas && this.visible(this.markers.get(id)))showAtlasPanel("markers",byId("map"),false);
      this.select(id,onAtlas ? byId("map") : document.activeElement);
    };
    map.onPinCluster=ids=>{
      const onAtlas=routeView()==="atlas";
      if(onAtlas)showAtlasPanel("markers",byId("map"),false);
      this.open(ids,onAtlas ? byId("map") : document.activeElement);
    };
  }

  update(overlay,focus,reason,active) {
    const checkpoint=this.map.savedOverlay;
    const liveWaypoints=active && this.map.availableLiveWaypoints?.()!=null;
    const scope=JSON.stringify([state.campaign,state.snapshot?.sessionId,checkpoint?.sequence,checkpoint?.layerId]);
    if(scope!==this.destinationScope){
      this.destinationScope=scope;this.destinations.clear();this.viewerId=null;this.selectedId=null;
    }
    const rows=active && focus ? (this.map.availableDestinations?.() ?? this.map.availableSavedMarkers() ?? null) : null;
    const viewer=(overlay || liveWaypoints || rows?.length) && focus ? focus.id : null;
    if(viewer!==this.viewerId){
      this.close();this.cluster=null;this.search.value="";
      this.viewerId=viewer;this.selectionOrigin=null;
      this.selectedId=this.destinations.get(viewer) || null;
    }
    if(rows!==this.rawRows){
      const key=rows && JSON.stringify(rows.map(row=>[row.id,row.label,row.type,row.x,row.y,row.z,row.live,row.otherFloor,markerJournal(row)]));
      if(key!==this.catalogKey){
        this.catalogKey=key;
        this.markers=new Map(list(rows).filter(row=>row?.id && Object.hasOwn(markerKinds,row.type)).map(row=>[row.id,row]));
        this.types=new Set([...this.markers.values()].map(marker=>marker.type));
        this.resultKey=null;
      }
      this.rawRows=rows;
    }
    if(!active){
      this.close();
      this.cluster=null;
    }
    const stamp=overlay?.savedAt || (this.types?.has("quest") ? checkpoint?.savedAt : null);
    if(stamp!==this.markerStamp){
      this.markerStamp=stamp;
      const date=new Date(stamp || "");
      this.sourceDate=num(date.getTime()) ? "From save · "+date.toLocaleDateString(undefined,{month:"short",day:"numeric"}) : "";
    }
    this.liveWaypoints=Boolean(liveWaypoints);
    this.overlay=overlay;this.focus=focus;this.reason=reason;
    this.refresh();
  }

  visible(marker) {
    return Boolean(marker && this.visibility[marker.type]);
  }

  refresh() {
    for(const [kind,button] of Object.entries(this.toggles)){
      const enabled=Boolean(this.overlay || this.types?.has(kind)) || (kind==="waypoint" && this.liveWaypoints);
      if(button.disabled===enabled)button.disabled=!enabled;
      const pressed=String(this.visibility[kind]);
      if(button.getAttribute("aria-pressed")!==pressed)button.setAttribute("aria-pressed",pressed);
    }
    if(this.selectedId && !this.visible(this.markers.get(this.selectedId))){
      const focus=this.detail.contains(document.activeElement);
      this.clear(focus && !byId("map-panel").hidden);
      return;
    }
    this.syncMap();
    this.renderDetail();
    if(!this.finder.hidden)this.renderResults();
  }

  syncMap() {
    const preferences={quests:Boolean((this.overlay || this.types?.has("quest")) && this.visibility.quest),
      locations:Boolean(this.overlay && this.visibility.location),
      waypoints:Boolean((this.overlay || this.liveWaypoints || this.types?.has("waypoint")) && this.visibility.waypoint),selectedId:this.selectedId};
    const signature=JSON.stringify(preferences);
    if(signature===this.preferencesKey)return;
    this.preferencesKey=signature;
    this.map.setPinPreferences?.(preferences);
  }

  open(ids,origin) {
    this.findOrigin=origin;
    if(ids || this.cluster)this.search.value="";
    this.cluster=ids ? new Set(ids) : null;
    this.resultKey=null;
    this.finder.hidden=false;
    this.find.setAttribute("aria-expanded","true");
    this.renderResults();
    const first=ids && this.results.querySelector("button");
    // Opening the full-screen legend on a phone should leave space for results.
    // Keep keyboard search immediate on desktop and when explicitly requested.
    const reading=!ids && origin===byId("atlas-markers") && window.matchMedia?.("(pointer: coarse)").matches;
    (first || (reading ? this.find : this.search.hidden ? byId("map-marker-heading") : this.search)).focus({preventScroll:true});
  }

  close(restore=false) {
    if(this.finder.hidden)return;
    this.finder.hidden=true;
    this.find.setAttribute("aria-expanded","false");
    if(restore)this.restoreFocus(this.findOrigin);
    this.findOrigin=null;
  }

  restoreFocus(origin) {
    const returnTo=origin?.isConnected && !origin.disabled && !origin.closest("[hidden]") &&
      typeof origin.focus==="function" && origin!==document.body ? origin : this.find;
    returnTo.focus({preventScroll:true});
  }

  select(id,origin) {
    const marker=this.markers.get(id);
    if(!this.visible(marker))return;
    this.selectionOrigin=this.finder.contains(origin) ? this.findOrigin : origin;
    this.selectedId=id;
    this.journalKey=null;
    if(this.viewerId)this.destinations.set(this.viewerId,id);
    this.close();this.syncMap();this.renderDetail();
    byId("map-marker-name").focus({preventScroll:true});
    if(routeView()==="atlas")this.controls.scrollTop=0;
  }

  clear(restore=false) {
    const origin=this.selectionOrigin;
    if(this.viewerId)this.destinations.delete(this.viewerId);
    this.selectedId=null;this.selectionOrigin=null;
    byId("map-marker-journal").open=false;
    this.syncMap();this.renderDetail();
    if(!this.finder.hidden)this.renderResults();
    if(restore)this.restoreFocus(origin);
  }

  showOnMap() {
    const marker=this.markers.get(this.selectedId);
    if(!this.visible(marker) || !this.map.centerOnPin?.(marker))return;
    this.close();
    if(routeView()==="atlas")showAtlasPanel("",null,false);
    byId("follow-player").setAttribute("aria-pressed","false");
    if(routeView()!=="atlas")byId("map-stage").scrollIntoView({block:"nearest"});
    byId("map").focus({preventScroll:true});
  }

  renderDetail() {
    const marker=this.markers.get(this.selectedId);
    this.detail.hidden=!marker;
    if(!marker)return;
    const relation=markerBearing(marker,this.focus);
    const position=!relation ? "" : relation.distance<.5 ? "At "+who(this.focus)+"’s position" :
      Math.round(relation.distance)+" m "+relation.direction+" of "+who(this.focus);
    byId("map-marker-kind").dataset.kind=marker.type;
    setText("map-marker-name",marker.label);
    const kind=marker.type==="waypoint" ? (marker.live ? "Discovered waypoint" : "Waypoint from save") : markerKinds[marker.type];
    setText("map-marker-position",[kind,marker.otherFloor,position].filter(Boolean).join(" · "));
    byId("waypoint-hint").hidden=marker.type!=="waypoint";
    const entries=markerJournal(marker),journal=byId("map-marker-journal");
    const key=JSON.stringify([marker.id,entries]);
    if(key===this.journalKey)return;
    this.journalKey=key;
    journal.open=Boolean(entries.length);journal.hidden=!entries.length;
    setText("map-marker-journal-heading",entries.length+(entries.length===1 ? " objective" : " objectives"));
    byId("map-marker-journal-list").replaceChildren(...entries.map(entry=>{
      const row=element("div","map-marker-journal-entry");
      if(entry.title)row.append(element("strong","",entry.title));
      if(entry.objective)row.append(element("p","",entry.objective));
      return row;
    }));
  }

  renderResults() {
    const query=markerSearchText(this.search.value.trim());
    const key=JSON.stringify([this.focus?.id,this.visibility,this.cluster && [...this.cluster],query]);
    this.search.hidden=!this.markers.size;
    setText("map-marker-heading",this.cluster ? "Markers at this point" : "Find markers");
    byId("map-marker-all").hidden=!this.cluster;
    if(key!==this.resultKey){
      this.resultKey=key;
      const focused=this.results.contains(document.activeElement) ? document.activeElement.dataset.markerId : null;
      const rows=[...this.markers.values()].filter(marker=>{
        if(!this.visible(marker) || (this.cluster && !this.cluster.has(marker.id)))return false;
        if(!query)return true;
        const terms=[marker.label,marker.otherFloor,markerKinds[marker.type],marker.type==="waypoint" ? "fast travel quick travel" : "",...markerJournal(marker).flatMap(entry=>[entry.title,entry.objective])];
        return terms.some(term=>markerSearchText(term).includes(query));
      });
      const distances=new Map(rows.map(marker=>[marker.id,markerBearing(marker,this.focus)?.distance ?? Infinity]));
      const rank=marker=>marker.type==="quest" ? 0 : marker.type==="waypoint" ? 1 : 2;
      rows.sort((a,b)=>{
        return rank(a)-rank(b) || distances.get(a.id)-distances.get(b.id) || a.label.localeCompare(b.label) || a.id.localeCompare(b.id);
      });
      const focusedId=rows.some(marker=>marker.id===focused) ? focused : rows[0]?.id;
      this.resultNodes=new Map(rows.map(marker=>[marker.id,this.resultNode(marker,marker.id===focusedId)]));
      this.results.replaceChildren(...[...this.resultNodes.values()].map(row=>row.item));
      if(focused)(this.resultNodes.get(focused)?.button ||
        (this.search.hidden ? byId("map-marker-heading") : this.search)).focus({preventScroll:true});
      if(!focused)this.results.scrollTop=0;
    }
    const size=this.resultNodes.size;
    const status=!this.overlay && !this.liveWaypoints && !this.markers.size ? this.reason : !this.markers.size ?
      (this.liveWaypoints ? "No discovered markers on this floor." : "No saved markers on this floor.") :
      !Object.values(this.visibility).some(Boolean) ? "Turn on a marker category to search." :
      !size ? query ? "No markers match your search." :
        this.cluster ? "No markers from this cluster are visible." : "No markers in the selected categories." :
      size+" "+(size===1 ? "marker" : "markers");
    const source=this.liveWaypoints && this.visibility.waypoint ? (this.sourceDate ?
      "Live waypoints · "+this.sourceDate : "Live waypoints") : this.sourceDate;
    setText("map-marker-status",[status,source].filter(Boolean).join(" · "));
    this.results.hidden=!size;
    const last=this.resultPosition;
    if(last?.rows===this.resultNodes && last.x===this.focus?.x && last.z===this.focus?.z && last.selected===this.selectedId)return;
    this.resultPosition={rows:this.resultNodes,x:this.focus?.x,z:this.focus?.z,selected:this.selectedId};
    for(const [id,row] of this.resultNodes){
      const marker=this.markers.get(id),position=markerBearing(marker,this.focus);
      const count=markerJournal(marker).length;
      const category=count ? count+(count===1 ? " objective" : " objectives") : markerKinds[marker.type];
      const caption=[category,marker.otherFloor].filter(Boolean).join(" · ")+(position && position.distance>=.5 ?
        " · "+Math.round(position.distance)+" m "+position.direction : "");
      if(row.meta.textContent!==caption)row.meta.textContent=caption;
      const pressed=String(id===this.selectedId);
      if(row.button.getAttribute("aria-pressed")!==pressed)row.button.setAttribute("aria-pressed",pressed);
    }
  }

  resultNode(marker,tabStop) {
    const item=element("li");
    const button=element("button","map-marker-result");button.type="button";button.tabIndex=tabStop ? 0 : -1;
    button.dataset.markerId=marker.id;
    const glyph=element("span","map-pin-glyph");glyph.dataset.kind=marker.type;glyph.setAttribute("aria-hidden","true");
    const copy=element("span","map-marker-result-copy");
    const meta=element("small","map-marker-result-meta");
    const entries=markerJournal(marker);
    copy.append(element("span","map-marker-result-name",marker.label),meta);
    if(entries.length){
      const line=element("span","objective-titles",entries.map(e=>e.title).filter(Boolean).join(" · "));
      if(line.textContent)copy.append(line);
    }
    button.append(glyph,copy);item.append(button);
    button.onclick=()=>this.select(marker.id,button);
    button.onfocus=()=>{
      const previous=this.results.querySelector('button[tabindex="0"]');
      if(previous && previous!==button)previous.tabIndex=-1;
      button.tabIndex=0;
    };
    return {item,button,meta};
  }

  moveResultFocus(event) {
    const buttons=[...this.results.querySelectorAll("button")],index=buttons.indexOf(event.target);
    if(index<0 || !["ArrowDown","ArrowUp","Home","End"].includes(event.key))return;
    const next=event.key==="Home" ? 0 : event.key==="End" ? buttons.length-1 :
      Math.max(0,Math.min(buttons.length-1,index+(event.key==="ArrowDown" ? 1 : -1)));
    event.preventDefault();buttons[next].focus();
  }
}

const markerFinder=new MapMarkerFinder(map);

function campMembers() {
  return state.savedCamp ? list(state.savedCamp.members) : list(state.snapshot?.camp);
}

function labelDuplicates(members) {
  const idsByName=new Map();
  for (const member of members) {
    const name=who(member);
    if (!idsByName.has(name)) idsByName.set(name,[]);
    idsByName.get(name).push(member.id);
  }
  for (const ids of idsByName.values()) {
    if (ids.length>1) ids.sort();
  }
  return members.map(member=>{
    const name=who(member), ids=idsByName.get(name);
    return ids.length===1 ? member : {...member,name:name+" "+(ids.indexOf(member.id)+1)};
  });
}

function displayFrame() {
  const active=state.snapshot;
  if (!active) return null;
  if (group==="party") return {...active,party:labelDuplicates(active.party)};
  const members=campMembers();
  return {
    party:labelDuplicates(members), focusId:members[0]?.id, region:"",
    savedAt:state.savedCamp?.savedAt || active.savedAt,
    saveLabel:state.savedCamp?.saveLabel || active.saveLabel,
    sessionId:(state.savedCamp?.sessionId || active.sessionId)+":camp", sequence:0
  };
}

function renderCampaignPicker() {
  const choices=Object.entries(state.campaigns || {});
  const picker=byId("campaign-select");
  const key=JSON.stringify(choices);
  if (key!==campaignsKey) {
    picker.replaceChildren(...choices.map(([slug,name])=>new Option(name,slug)));
    campaignsKey=key;
  }
  const named=choices.length>1;
  byId("campaign-control").hidden=!named;
  byId("game-name").hidden=named;
  if (state.campaign) picker.value=state.campaign;
  const label=state.campaigns?.[state.campaign];
  if (label && state.campaign!=="default") document.title=label+" · Camp Atlas";
  if (!named && label && state.campaign!=="default") setText("game-name",label);
}

function selected(frame) {
  if (!frame) return null;
  const pinned=pinnedId && frame.party.find(p=>p.id===pinnedId);
  if(pinned)return pinned;
  if(pinnedId){
    pinnedId=null;
    replaceRouteMember(null);
  }
  return (group==="party" && screenFollow.target(frame)) ||
    frame.party.find(p=>p.id===frame.focusId) || frame.party[0];
}

function routeView() {
  const hash=location.hash.slice(1), page=hash.split("?",1)[0];
  const view=normalizeMapView(page);
  if(view!==page)history.replaceState(null,"",location.pathname+location.search+"#"+view+hash.slice(page.length));
  return view || (onDesktop ? "map" : "atlas");
}

function memberLink(view,id,section,player=screenFollow.anchor?.id) {
  const params=new URLSearchParams();
  if(player)params.set("player",player);
  if(id)params.set("character",id);
  if(section)params.set("section",section);
  return "#"+view+(params.size ? "?"+params : "");
}

function linkToMember(link,view,id,section) {
  const hash=memberLink(view,id,section);
  if(link.getAttribute("href")!==hash)link.setAttribute("href",hash);
}

function replaceRouteMember(id) {
  const view=routeView();
  if(!memberViews.includes(view))return;
  const section=view==="sheet" ? new URLSearchParams(location.hash.split("?")[1]).get("section") : null;
  const hash=memberLink(view,id,section);
  if(location.hash!==hash)history.replaceState(null,"",location.pathname+location.search+hash);
}

function selectMember(id) {
  if(group==="party" && screenFollow.split && !screenFollow.anchor){
    const leader=screenFollow.leaderOf(id);
    if(leader)screenFollow.choose(leader,state.snapshot);
  }
  pinnedId=id;
  replaceRouteMember(id);
  map.follow=true;
  if(partyToggle.getAttribute("aria-expanded")==="true")closeCompactParty(true);
  render();
  if(!byId("map-panel").hidden)map.recenter();
}

function closeCompactParty(restoreFocus=false) {
  partyToggle.setAttribute("aria-expanded","false");
  if(restoreFocus && compactLayout?.matches)focusControl(partyToggle);
}

function placeRosterAfterSheet(afterSheet) {
  const roster=byId("party-panel"),workspace=roster.parentElement;
  if(!workspace || (afterSheet ? workspace.lastElementChild : workspace.firstElementChild)===roster)return;
  const focused=roster.contains(document.activeElement) ? document.activeElement : null;
  if(afterSheet)workspace.append(roster);
  else workspace.prepend(roster);
  if(focused)focusControl(focused);
}

partyToggle.onclick=()=>{
  partyToggle.setAttribute("aria-expanded",String(partyToggle.getAttribute("aria-expanded")!=="true"));
  render();
};
compactLayout?.addEventListener("change",()=>{
  const focusWasInParty=byId("party-panel").contains(document.activeElement);
  closeCompactParty(focusWasInParty);
  render();
});
byId("display").addEventListener("keydown",event=>{
  if(event.key==="Escape" && !event.defaultPrevented && partyToggle.getAttribute("aria-expanded")==="true" &&
     (event.target===partyToggle || byId("party-panel").contains(event.target))){
    event.preventDefault();closeCompactParty(true);
  }
});
const feedReadout=byId("feed-readout");
feedReadout.addEventListener("keydown",event=>{
  if(event.key==="Escape" && feedReadout.open){
    event.preventDefault();feedReadout.open=false;feedReadout.querySelector("summary").focus();
  }
});
document.addEventListener("pointerdown",event=>{
  if(feedReadout.open && !feedReadout.contains(event.target))feedReadout.open=false;
});

function classSummary(p, levels=false) {
  return cls(p).map(c=>{
    const label=titleCase(c.name)+(levels && num(c.level) ? " "+c.level : "");
    return levels && c.subclass ? label+" ("+titleCase(c.subclass)+")" : label;
  }).join(" / ");
}

function rosterMeta(p) {
  return [num(p.level) ? "Lv. "+p.level : "",classSummary(p)].filter(Boolean).join(" · ");
}

function subregionName(frame,member,region) {
  const sub=member.subregion || (region && region===frame.region && member.id===frame.focusId && frame.subregion);
  return knownSubregions[sub] || (typeof sub==="string" && !sub.includes("_") ? sub : "");
}

function partyPlaces(frame,focus,showRoster) {
  const places=new Map(),floorsByRegion=new Map();
  for(const p of frame.party){
    const {region,layer}=memberMapArea(manifest,frame,p);
    const regionName=manifest.regions[region]?.name || knownRegions[region] || region;
    const sub=subregionName(frame,p,region);
    const floorName=layer?.id==="rivington" ? "Rivington exterior" : layer?.name;
    const name=(layer?.building ? floorName : sub || floorName) || regionName || "";
    const positioned=Boolean(region && num(p.x) && num(p.z));
    const areaKey=positioned && layer ? region+"/"+layer.id : "";
    places.set(p.id,{region,regionName,layer,sub,name,positioned,areaKey});
    if(region){
      if(!floorsByRegion.has(region))floorsByRegion.set(region,new Set());
      if(areaKey)floorsByRegion.get(region).add(areaKey);
    }
  }
  const areaCount=[...floorsByRegion.values()].reduce((n,floors)=>n+Math.max(1,floors.size),0);
  const here=places.get(focus.id);
  if(!showRoster)return {here,areaCount};
  const locations=new Map();
  const actors=new Map(frame.party.map(p=>[p.id,p]));
  for(const p of frame.party){
    const place=places.get(p.id);
    const owner=actors.get(p.ownerId), base=owner && places.get(owner.id);
    let label="",detail="",kind="here";
    if(!place.positioned){
      kind="unknown";label="Position unavailable";
      detail=[place.regionName,label].filter(Boolean).join(" · ");
    }else if(base?.positioned && place.areaKey && place.areaKey===base.areaKey){
      // Summons always report back to their owner, even while inspecting a
      // sibling or a different player. Compare distances only on one floor.
      const relative=markerBearing(p,owner);
      kind=relative.distance>=30 ? "away" : "here";
      label=relative.distance<1 ? "With "+who(owner) :
        Math.round(relative.distance)+" m "+relative.direction+" of "+who(owner);
      detail=[label,place.name].filter(Boolean).join(" · ");
    }else if(owner){
      kind=base?.positioned && (place.region!==base.region || (place.areaKey && base.areaKey && place.areaKey!==base.areaKey)) ? "other" : "unknown";
      label=place.name || place.regionName || "Location unavailable";
      detail=label+" · Follows "+who(owner);
    }else if(p.id!==focus.id && (place.region!==here.region || (place.areaKey && here.areaKey && place.areaKey!==here.areaKey))){
      kind="other";label=place.name;detail=place.name;
    }else if(p.id!==focus.id && place.areaKey && place.areaKey===here.areaKey){
      const relative=markerBearing(p,focus);
      if(relative.distance>=30){
        kind="away";label=Math.round(relative.distance)+" m "+relative.direction;
        detail=label+" of "+who(focus)+" · "+place.name;
      }else if(areaCount>1 || (place.sub && place.sub!==here.sub)){
        label=place.name;detail=place.name;
      }
    }else if(areaCount>1 || !place.layer || !here.areaKey){
      label=place.name;detail=place.name;
    }
    locations.set(p.id,{label,detail,kind,areaKey:place.areaKey,areaName:place.name});
  }
  return {here,locations,areaCount};
}

function memberButton(p) {
  const b=element("button","member");
  b.type="button";
  b.dataset.id=p.id;
  b.setAttribute("aria-label","Select "+who(p));
  const initial=Array.from(who(p))[0];
  const src=portraitURL(p);
  const symbol=element("span","monogram"+(src?" has-portrait":""),src?"":initial);
  symbol.setAttribute("aria-hidden","true");
  const image=artImage(src,"party-portrait");
  if(image)symbol.append(image);
  if(image && num(p.hp) && num(p.maxHp))symbol.append(element("span","portrait-hp",p.hp+"/"+p.maxHp));
  const text=element("span","member-text");
  text.append(element("span","member-name",who(p)));
  const meta=rosterMeta(p);
  if (meta) text.append(element("span","member-meta",meta));
  if (num(p.hp)) {
    const hp=element("span","member-hp");
    if (num(p.maxHp) && p.maxHp>0) {
      const line=element("span","health-line"), ink=element("i");
      ink.style.width=Math.max(0,Math.min(100,100*p.hp/p.maxHp))+"%";
      line.setAttribute("aria-hidden","true");
      line.append(ink);hp.append(line);
    }
    hp.append(document.createTextNode(hpText(p)+" HP"));text.append(hp);
  }
  const place=element("span","member-meta member-place");
  place.hidden=true;text.append(place);
  b.append(symbol,text);
  return b;
}

function renderRoster(frame,focus,places) {
  const roster=byId("roster");
  if(groupedRoster) {
    const split=group==="party" && screenFollow.split;
    groupedRoster(roster,split ? screenFollow.ordered(frame.party) : frame.party,focus.id,{
      campaign:state.campaign,session:frame.sessionId,group,players:split ? screenFollow.groups : null,
      myPlayer:split ? screenFollow.player : null,
      onSelect:selectMember,locations:places.locations,showPlaceHeadings:group==="party"});
  } else {
    const key=JSON.stringify([assetRevision(),frame.party.map(p=>[p.id,p.name,p.level,p.hp,p.maxHp,p.classes,p.portraitIcon])]);
    if (key!==rosterKey) {
      const activeId=document.activeElement?.closest(".member")?.dataset.id;
      roster.replaceChildren(...frame.party.map(memberButton));
      if (activeId) Array.from(roster.children).find(b=>b.dataset.id===activeId)?.focus({preventScroll:true});
      rosterKey=key;
    }
    for (const b of roster.children){
      b.setAttribute("aria-pressed",String(b.dataset.id===focus.id));
      const context=places.locations.get(b.dataset.id),line=b.querySelector(".member-place");
      const label=context?.label || "";
      if(line.textContent!==label)line.textContent=label;
      line.hidden=!label;
      const detail=context?.detail || "";
      if(b.title!==detail)b.title=detail;
      if(detail)b.setAttribute("aria-description",detail);
      else b.removeAttribute("aria-description");
    }
  }
  const reserves=campMembers().length, active=state.snapshot.party.length;
  byId("roster-groups").hidden=!reserves;
  setText("roster-heading",reserves ? "Characters" : "Party");
  setText("party-count",reserves ? (active+reserves)+" total" : active+(active===1 ? " member" : " members"));
  setText("show-party","Active party · "+active);
  setText("show-camp","In camp · "+reserves);
  for(const which of ["party","camp"]){
    const button=byId("show-"+which), pressed=String(group===which);
    if(button.getAttribute("aria-pressed")!==pressed)button.setAttribute("aria-pressed",pressed);
  }
  let foot=places.areaCount>1 ? "Party in "+places.areaCount+" map areas" : "";
  if (group==="camp") foot="Recruited companions at the time of the save.";
  setText("party-foot",foot);
}

function sheetVisible(view=routeView()) {
  return view==="sheet" || (view==="atlas" && ["inventory","spellbook"].includes(atlasPanel));
}

function focusControl(control) {
  if(!control?.isConnected || control.disabled || control.closest("[hidden]"))return false;
  control.focus({preventScroll:true});
  return true;
}

function updateFullscreenControl() {
  const button=byId("atlas-fullscreen");
  if(!button)return;
  const root=document.documentElement;
  const owns=atlasOwnsFullscreen && document.fullscreenElement===root;
  const label=owns ? "Exit browser fullscreen" : "Enter browser fullscreen";
  button.hidden=!root.requestFullscreen || document.fullscreenEnabled===false;
  button.disabled=Boolean(document.fullscreenElement && !owns && !atlasFullscreenPending);
  button.setAttribute("aria-pressed",String(owns));
  button.setAttribute("aria-label",label);
  button.title=label;
}

async function leaveAtlasFullscreen() {
  if(!atlasOwnsFullscreen || document.fullscreenElement!==document.documentElement)return;
  try { await document.exitFullscreen(); }
  catch { /* The browser can refuse while its window is inactive. */ }
  finally {
    atlasOwnsFullscreen=document.fullscreenElement===document.documentElement;
    updateFullscreenControl();
  }
}

async function toggleAtlasFullscreen() {
  if(routeView()!=="atlas" || atlasFullscreenPending)return;
  if(atlasOwnsFullscreen){await leaveAtlasFullscreen();return;}
  if(document.fullscreenElement || !document.documentElement.requestFullscreen || document.fullscreenEnabled===false)return;
  atlasFullscreenPending=true;
  updateFullscreenControl();
  try {
    await document.documentElement.requestFullscreen();
    atlasOwnsFullscreen=document.fullscreenElement===document.documentElement;
    if(routeView()!=="atlas")await leaveAtlasFullscreen();
  }catch { /* The CSS viewport remains available when native fullscreen is denied. */ }
  finally {atlasFullscreenPending=false;updateFullscreenControl();}
}

function renderAtlasChrome(active,hasFocus) {
  if(!byId("nav-atlas"))return;
  const wasActive=document.body.dataset.view==="atlas";
  if(!active && !wasActive)return;
  const panel=active && hasFocus ? atlasPanel : "";
  linkToMember(byId("atlas-back"),"map",pinnedId);
  if(active && wasActive && document.body.dataset.atlasPanel===panel && byId("atlas-party").disabled===!hasFocus)return;
  if(active)document.body.dataset.view="atlas";
  else delete document.body.dataset.view;
  const legend=byId("atlas-legend-layers");
  if(legend && active!==wasActive){
    // Move the actual controls so their selection, focus semantics and event handlers stay intact.
    const layer=byId("layer-control"),fog=byId("saved-map-controls");
    if(active)legend.append(layer,fog);
    else {byId("map-stage").append(layer);byId("map-panel").append(fog);}
  }
  document.body.dataset.atlasPanel=panel;
  byId("party-panel").hidden=active && panel!=="party";
  byId("map-marker-controls").hidden=active && panel!=="markers";
  const obstruction=panel ? byId(atlasPanels[panel]) : null;
  if(obstruction!==atlasObstruction){atlasObstruction=obstruction;map.setObstruction?.(obstruction);}
  for(const name of Object.keys(atlasPanels)){
    const button=byId("atlas-"+name);
    button.disabled=!hasFocus;
    button.setAttribute("aria-pressed",String(panel===name));
  }
  const close=byId("atlas-panel-close");
  close.hidden=!panel;
  if(panel){
    close.setAttribute("aria-controls",atlasPanels[panel]);
    close.setAttribute("aria-label","Close "+(panel==="markers" ? "map legend" : panel));
  }
  updateFullscreenControl();
  map.invalidateObstructions?.();
}

function renderAtlasHud(focus,area,detail,mode) {
  if(!byId("atlas-area") || routeView()!=="atlas")return;
  setText("atlas-area",area || (focus ? "Location unavailable" : "Camp Atlas"));
  setText("atlas-area-detail",detail);
  setText("atlas-character",focus ? who(focus) : "");
  byId("atlas-feed").dataset.mode=mode;
  setText("atlas-feed",byId("feed-status").textContent);
}

function showAtlasPanel(panel,origin,moveFocus=true) {
  if(routeView()!=="atlas" || !byId("nav-atlas") || (panel && byId("display").hidden))return;
  const previous=atlasPanel, returnTo=atlasPanelOrigin;
  if(panel===previous && !moveFocus)return;
  if(previous==="markers" && panel!=="markers")markerFinder.close();
  if(sheetVisible())dismissNativeTooltip(byId("sheet-body"));
  atlasPanel=panel;
  atlasPanelOrigin=panel ? (origin || returnTo) : null;
  if(panel==="inventory")atlasSheetPage="equipment";
  else if(panel==="spellbook")atlasSheetPage="spellbook";
  render();syncAssets();
  if(!moveFocus)return;
  if(!panel){focusControl(returnTo) || focusControl(byId("map")) || focusControl(byId("atlas-back"));return;}
  if(panel==="markers"){markerFinder.open(null,atlasPanelOrigin);return;}
  if(panel==="party"){
    focusControl(byId("roster").querySelector('button[aria-pressed="true"]')) || focusControl(byId("atlas-panel-close"));
    return;
  }
  if(panel==="inventory")characterSheet?.showMode("backpack");
  focusControl(byId("section-"+atlasSheetPage)) || focusControl(byId("atlas-panel-close"));
}

function updateConditionMessage(){
  const panel=byId("sheet-panel");
  const show=!panel.hidden && panel.dataset.page==="conditions" && !panel.querySelector(".condition-list");
  byId("no-conditions").hidden=!show;
  if(show)setText("no-conditions",!characterSheet?.data ? "Reading conditions…" : characterSheet.source==="save" ?
    "Load your campaign in Baldur’s Gate 3 to see active conditions." : "No active conditions to show.");
}

function render() {
  // Async assets and saved-map reads may finish after the tab goes into the background.
  // The next visible render uses their already-updated state.
  if(document.hidden)return;
  renderCampaignPicker();
  if(group==="camp" && pinnedId && state.source==="live" && state.snapshot?.party.some(p=>p.id===pinnedId)){
    group="party";map.follow=true;
  }
  if (group==="camp" && !campMembers().length) {
    group="party";pinnedId=null;replaceRouteMember(null);
  }
  updateScreenPlayer();
  const frame=displayFrame(), focus=selected(frame);
  const source=group==="camp" ? "save" : state.source;
  const stamp=group==="camp" ? frame?.savedAt : state.updatedAt;
  const mode=disconnected ? "offline" : source;
  byId("feed-status").dataset.mode=mode;setText("feed-status",sourceNames[mode] || "Waiting");
  byId("empty").hidden=Boolean(focus);
  byId("display").hidden=!focus;
  const view=routeView(),sheet=view==="sheet",atlas=view==="atlas",details=sheetVisible(view);
  const sheetPanel=byId("sheet-panel");
  byId("map-panel").hidden=sheet;
  sheetPanel.hidden=!focus || !details;
  vitalsHost.hidden=!sheet || !focus;
  renderAtlasChrome(atlas,Boolean(focus));
  placeRosterAfterSheet(sheet && !compactLayout?.matches);
  const rail=byId("atlas-party-rail");
  if(rail){
    rail.hidden=!(atlas && !atlasPanel && focus && partyRail);
    if(!rail.hidden)partyRail(rail,screenFollow.ordered(state.snapshot.party),focus.id,{
      campaign:state.campaign,session:state.snapshot.sessionId,onSelect:selectRailMember,players:screenFollow.groups
    });
  }
  for (const [target,current] of [["map",!sheet && !atlas],["sheet",sheet],["atlas",atlas]]) {
    const nav=byId("nav-"+target);
    if(!nav)continue;
    linkToMember(nav,target,pinnedId);
    if(current)nav.setAttribute("aria-current","page");else nav.removeAttribute("aria-current");
  }
  if (!focus) {
    setText("time-label","Waiting for a game update");
    byId("update-time").hidden=true;
    renderAtlasHud(null,"","",mode);
    map.suspend();
    partyEdges?.clear();
    markerFinder.update(null,null,"Saved map markers are unavailable.",false);
    characterSheet?.hide();lastView=null;
    setText("empty-heading",statusError ? "Campaign unavailable" : disconnected ? "Display disconnected" : "Waiting for your party");
    setText("empty-detail",statusError || (disconnected ? "Open Camp Atlas on the game PC. This screen will reconnect automatically." : "Open Baldur’s Gate 3 and load a campaign. Your map will appear here automatically."));
    byId("empty-screens").hidden=Boolean(statusError || disconnected || byId("open-screens").hidden);
    return;
  }
  const showRoster=atlas ? atlasPanel==="party" : !compactLayout?.matches || partyToggle.getAttribute("aria-expanded")==="true";
  const places=partyPlaces(frame,focus,showRoster);
  const {regionName,sub,layer}=places.here;
  setText("view-title",sheet ? who(focus) : regionName || "Location unavailable");
  const layerName=layer?.name!==regionName ? layer?.name : "";
  const namedView=Boolean(pinnedId || places.areaCount>1);
  const placeName=namedView ? places.here.name : "";
  const subName=layer?.building ? layerName : sub || layerName || (placeName!==regionName ? placeName : "");
  renderAtlasHud(focus,regionName,subName,mode);
  const saveLabel=(frame.saveLabel || "Saved campaign").replace(/^QuickSave_(\d+)$/,"Quicksave $1").replace(/^HonourMode$/,"Honour Mode");
  const hero=byId("hero-frame");
  const portrait=sheet ? portraitURL(focus) : "";
  hero.hidden=!portrait;
  if(portrait && hero.firstElementChild?.getAttribute("src")!==portrait){
    hero.replaceChildren(artImage(portrait,"hero-portrait"));
  }
  setText("view-subtitle",sheet ? classSummary(focus) :
    [namedView ? who(focus) : "",subName,source==="save" ? saveLabel : ""].filter(Boolean).join(" · "));
  const updateLabel={save:"Campaign saved",live:"Game updated",lastSeen:"Last game update"};
  setText("time-label",stamp ? updateLabel[source] || "Updated" : "Update time unavailable");
  byId("update-time").hidden=!stamp;
  if(!atlas)updateClock(stamp,source);
  if(showRoster)renderRoster(frame,focus,places);
  const sectionParam=location.hash.startsWith("#sheet?") ? new URLSearchParams(location.hash.slice(6)).get("section") : "";
  const page=atlas ? atlasSheetPage : sheetPages.includes(sectionParam) ? sectionParam : "equipment";
  const sections=details && state.viewerVersion>=3;
  const headerBuild=sheet && sections && page==="equipment";
  buildHost.hidden=buildToggle.hidden=!headerBuild;
  byId("sheet-navigation").hidden=!sections;
  sheetPanel.dataset.page=sections ? page : "";
  if(sections){
    for(const section of sheetPages){
      const link=byId("section-"+section);
      linkToMember(link,"sheet",screenFollow.anchor && !pinnedId ? null : focus.id,section);
      if(section===page)link.setAttribute("aria-current","page");else link.removeAttribute("aria-current");
    }
  }
  if(details){
    const detailView=sheetView();
    detailView.placeSummary(headerBuild ? buildHost : null,sheet ? vitalsHost : null);
    detailView.show(focus,source,stamp,frame.sessionId,state.campaign || requestedCampaign,disconnected);
  }
  else if(characterSheet?.key)characterSheet.hide();
  updateConditionMessage();
  if(sheet || document.hidden){map.suspend();partyEdges?.clear();}
  else map.update(frame,focus,disconnected ? "offline" : source,false,state.campaign,state.savedCheckpoint?.sequence);
  renderMapTracking();
  const usableOverlay=!sheet && group==="party" && !disconnected && map.availableSavedOverlay();
  byId("saved-map-controls").hidden=!usableOverlay;
  if(!document.hidden){
    const markerReason=group!=="party" ? "Select the active party to view its saved markers." :
      disconnected ? "Map markers are unavailable while Camp Atlas reconnects." :
      !places.here.positioned ? "Map markers need a known character position." :
      overlay ? "No saved markers match this character’s map." :
      overlayController ? "Reading saved map markers…" : "No saved map markers match this campaign and save.";
    markerFinder.update(usableOverlay || null,focus,markerReason,!sheet);
  }
  if(usableOverlay && lastOverlayDate!==overlay.savedAt) {
    lastOverlayDate=overlay.savedAt;
    const date=new Date(overlay.savedAt);
    setText("saved-map-date","From save · "+date.toLocaleDateString(undefined,{month:"short",day:"numeric"}));
    byId("saved-map-date").title=date.toLocaleString();
  }
  lastView={frame,focus,source,places};
}

byId("roster").addEventListener("click",e=>{
  if(groupedRoster)return;
  const button=e.target.closest("button[data-id]");
  if (button) selectMember(button.dataset.id);
});
function showGroup(which) {
  group=which;
  pinnedId=which==="camp" ? campMembers()[0]?.id || null : null;
  replaceRouteMember(pinnedId);
  map.follow=true;render();
}
function selectRailMember(id) {
  group="party";
  selectMember(id);
}
byId("show-party").onclick=()=>showGroup("party");
byId("show-camp").onclick=()=>showGroup("camp");
byId("follow-player").onclick=()=>{
  if(screenFollow.split && !screenFollow.anchor){openPlayerPicker();return;}
  showGroup("party");map.recenter();
};
for(const id of ["saved-map-fog","settings-fog"]){
  byId(id).onchange=()=>setFog(byId(id).checked,true);
}
byId("settings-dismiss").onclick=()=>byId("map-settings").close();
byId("settings-player").onclick=()=>{byId("map-settings").close();openPlayerPicker();};
byId("map-layer").addEventListener("change",render);
byId("campaign-select").onchange=e=>{
  const url=new URL(location.href);
  url.searchParams.set("campaign",e.target.value);
  url.hash=memberLink(routeView(),null,routeView()==="sheet" ? new URLSearchParams(location.hash.split("?")[1]).get("section") : null,null);
  location.assign(url.href);
};
function selectLinkedMember(frame){
  if(!frame || !memberViews.includes(routeView()))return;
  const params=new URLSearchParams(location.hash.split("?")[1]);
  const requested=avatarKey(params.get("player"));
  if(requested && requested!==screenFollow.anchor?.id)screenFollow.choose(requested,frame);
  const linked=params.get("character");
  const id=memberIdPattern.test(linked || "") ? linked.toLowerCase() : linked;
  if(!id){pinnedId=null;group="party";return;}
  // An older character link to an avatar is also a useful first choice.
  // Once bound, inspecting the other party must never change this preference.
  if(!requested && !screenFollow.anchor && screenFollow.split && screenFollow.leaderOf(id)===id){
    screenFollow.choose(id,frame);
    if(routeView()!=="sheet"){
      pinnedId=null;group="party";replaceRouteMember(null);return;
    }
  }
  if(frame.party.some(m=>m.id===id)){group="party";pinnedId=id;}
  else if(campMembers().some(m=>m.id===id)){group="camp";pinnedId=id;}
  else {group="party";pinnedId=null;replaceRouteMember(null);}
  if(pinnedId===id && routeView()==="sheet" && params.get("section")==="backpack")sheetView().showMode("backpack");
}

function routeChanged(restoreFocus=false){
  // Reopening a link in an already connected tab can be a same-document navigation.
  consumeInvitation();
  const before=currentRoute, next=routeView();
  currentRoute=next;
  if(before!==next){closeCompactParty();feedReadout.open=false;}
  if(next==="atlas" && before!=="atlas")markerFinder.close();
  if(before==="atlas" && next!=="atlas"){
    if(atlasPanel==="markers")markerFinder.close();
    atlasPanel="";atlasPanelOrigin=null;
    void leaveAtlasFullscreen();
  }
  selectLinkedMember(state.snapshot);render();syncAssets();
  if(next==="atlas" && before!=="atlas" && restoreFocus){
    focusControl(byId("map")) || focusControl(byId("atlas-back"));
  }else if(before==="atlas" && next!=="atlas" && (restoreFocus || document.activeElement?.closest("[hidden]"))){
    focusControl(byId("nav-atlas"));
  }
}

function navigateWithFocus(hash){
  history.pushState(null,"",location.pathname+location.search+hash);
  routeChanged(true);
}

function plainActivation(event){
  return !event.defaultPrevented && event.button===0 && !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey;
}

function bindScreens() {
  if(!onDesktop){
    // Viewer settings are local. No admin API or screen-sharing UI on phones.
    for(const id of ["open-settings","atlas-settings"]){
      const button=byId(id);
      button.hidden=false;button.href="#map-settings";
      button.onclick=event=>{event.preventDefault();byId("map-settings").showModal();};
    }
    const leave=byId("leave-screen");
    leave.hidden=false;
    leave.onclick=async()=>{
      leave.disabled=true;
      try{
        const response=await fetch("/connect",{method:"POST",body:new URLSearchParams({action:"leave"})});
        if(!response.ok)throw new Error();
        location.reload();
      }catch{
        leave.textContent="Couldn’t disconnect. Retry";
        leave.disabled=false;
      }
    };
    return;
  }
  for(const id of ["open-screens","atlas-screens","empty-screens","open-settings","atlas-settings"]){
    const link=byId(id);
    if(!link)continue;
    const settings=id.endsWith("-settings");
    link.hidden=false;
    link.href="/screens"+location.search+(settings?"#settings":"");
    link.addEventListener("click",async event=>{
      if(!plainActivation(event))return;
      event.preventDefault();
      if(link.hasAttribute("aria-busy"))return;
      link.setAttribute("aria-busy","true");
      try{
        const {openScreens}=await import("/screens.js");
        await openScreens({campaign:state.campaign || requestedCampaign,character:pinnedId,returnFocus:link,settings,
          fog:{value:byId("saved-map-fog").checked,set:value=>setFog(value,true)}});
      }catch{
        location.assign(link.href);
      }finally{
        link.removeAttribute("aria-busy");
      }
    });
  }
}

function bindAtlas(){
  const entry=byId("nav-atlas");
  if(!entry)return;
  entry.addEventListener("click",event=>{
    if(!plainActivation(event) || routeView()==="atlas")return;
    event.preventDefault();navigateWithFocus(memberLink("atlas",pinnedId));
    void toggleAtlasFullscreen();
  });
  byId("atlas-back").addEventListener("click",event=>{
    if(!plainActivation(event))return;
    event.preventDefault();navigateWithFocus(memberLink("map",pinnedId));
  });
  byId("atlas-fullscreen").onclick=toggleAtlasFullscreen;
  document.addEventListener("fullscreenchange",()=>{
    if(document.fullscreenElement!==document.documentElement)atlasOwnsFullscreen=false;
    updateFullscreenControl();
  });
  byId("atlas-panel-close").onclick=()=>showAtlasPanel("");
  for(const panel of Object.keys(atlasPanels)){
    const button=byId("atlas-"+panel);
    button.onclick=()=>showAtlasPanel(atlasPanel===panel ? "" : panel,button);
  }
  for(const section of sheetPages){
    byId("section-"+section).addEventListener("click",event=>{
      if(routeView()!=="atlas" || !plainActivation(event))return;
      event.preventDefault();
      if(atlasSheetPage!==section)dismissNativeTooltip(byId("sheet-body"));
      atlasSheetPage=section;
      if(section!=="conditions")atlasPanel=section==="spellbook" ? "spellbook" : "inventory";
      render();syncAssets();
      if(section==="equipment")characterSheet?.showMode("equipped");
    });
  }
  document.addEventListener("keydown",event=>{
    if(routeView()!=="atlas" || event.defaultPrevented || event.isComposing || event.repeat ||
      event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
      document.querySelector("dialog[open], #sheet-item-preview:not([hidden])"))return;
    const target=event.target;
    if(event.key==="Escape"){
      const editable=target.closest?.("input:not([type=search]), textarea, select, [contenteditable]:not([contenteditable=false])");
      if(editable || (target.type==="search" && target.value))return;
      event.preventDefault();
      if(atlasPanel)showAtlasPanel("");else navigateWithFocus(memberLink("map",pinnedId));
      return;
    }
    if(byId("display").hidden || target.closest?.("input, textarea, select, [role=textbox], [contenteditable]:not([contenteditable=false])"))return;
    if(event.key==="Home" && !atlasPanel){
      event.preventDefault();map.recenter();focusControl(byId("map"));return;
    }
    const key=event.key.toLowerCase();
    if(!Object.hasOwn(atlasShortcuts,key))return;
    const panel=atlasShortcuts[key];
    event.preventDefault();showAtlasPanel(atlasPanel===panel ? "" : panel,document.activeElement);
  });
}

bindAtlas();
bindScreens();
window.addEventListener("hashchange",()=>routeChanged());

const liveClock=new Intl.DateTimeFormat(undefined,{timeStyle:"medium"});
const checkpointClock=new Intl.DateTimeFormat(undefined,{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
let clockSecond=null, clockStyle=null;
function updateClock(stamp,source){
  if(!stamp)return;
  const el=byId("update-time"),moment=new Date(stamp);
  const second=Math.floor(moment.getTime()/1000);
  if(!Number.isFinite(second))return;
  if(el.dateTime!==stamp)el.dateTime=stamp;
  const style=source==="live" && !disconnected ? liveClock : checkpointClock;
  if(second===clockSecond && clockStyle===style)return;
  clockSecond=second;clockStyle=style;
  setText("update-time",style.format(moment));
  el.title=moment.toLocaleString();
}

function sameFieldsExcept(a,b,first,second,third) {
  if(a===b)return true;
  if(!a || !b || Object.keys(a).length!==Object.keys(b).length)return false;
  return Object.keys(a).every(k=>Object.hasOwn(b,k) && (k===first || k===second || k===third || Object.is(a[k],b[k])));
}

function onlyPartyMoved(previous,next) {
  return Array.isArray(previous) && Array.isArray(next) && previous.length===next.length &&
    next.every((member,i)=>sameFieldsExcept(previous[i],member,"x","y","z"));
}

function partyCoordinatesChanged(previous,next) {
  return previous!==next && next?.some((member,i)=>{
    const before=previous?.[i];
    return before && before.id===member.id &&
      (before.x!==member.x || before.y!==member.y || before.z!==member.z);
  });
}

function advancePartyMovement() {
  if(group==="camp"){advanceVisibleClock();return true;}
  const frame=displayFrame(), focus=selected(frame);
  if(!focus || lastView.focus.id!==focus.id)return false;
  const view=routeView(), showRoster=view==="atlas" ? atlasPanel==="party" :
    !compactLayout?.matches || partyToggle.getAttribute("aria-expanded")==="true";
  const places=partyPlaces(frame,focus,showRoster), prior=lastView.places, here=places.here;
  if(prior.areaCount!==places.areaCount || prior.here.region!==here.region || prior.here.layer!==here.layer ||
     prior.here.positioned!==here.positioned || prior.here.sub!==here.sub)return false;
  const source=state.source;
  if(showRoster)renderRoster(frame,focus,places);
  if(view!=="sheet"){
    // The map's post-draw callback writes the coordinates after measuring the viewport.
    map.update(frame,focus,source,false,state.campaign,state.savedCheckpoint?.sequence);
    markerFinder.focus=focus;
    if(markerFinder.selectedId)markerFinder.renderDetail();
    if(!markerFinder.finder.hidden)markerFinder.renderResults();
  }
  lastView={frame,focus,source,places};
  advanceVisibleClock();
  return true;
}

function advanceVisibleClock() {
  const {frame,source}=lastView;
  const stamp=group==="camp" ? frame.savedAt : state.updatedAt;
  if(routeView()!=="atlas")updateClock(stamp,source);
  if(sheetVisible())characterSheet?.refresh(stamp);
}

function advanceClockOnly() {
  advanceVisibleClock();
  const {frame,focus,source}=lastView;
  if(routeView()!=="sheet" && group==="party" && !map.acceptHeartbeat?.(state.snapshot.sequence)){
    // Timestamp-only reports still establish cadence for the next actual stride.
    map.update({...state.snapshot,party:frame.party},focus,source,false,state.campaign,state.savedCheckpoint?.sequence);
  }
}

function syncAssets() {
  if(document.hidden || !state.campaign)return;
  const view=sheetVisible() && !byId("sheet-panel").hidden ? "sheet" : "map",revision=state.artRevision ?? "";
  if(view==="map" && assetLoads.sheet){
    assetLoads.sheet.controller.abort();assetLoads.sheet=null;assetChecks.sheet=null;
  }
  // Old listeners may have no revision. Preserve their periodic refresh.
  const version=revision || "legacy-"+Math.floor(performance.now()/30000);
  if(assetKeys.sheet===version || (view==="map" && assetLoads.sheet?.version===version))return;
  const portraitIcons=view==="map" ? [...new Set([...list(state.snapshot?.party),...campMembers()]
    .map(row=>row.portraitIcon).filter(key=>typeof key==="string" && key))].sort() : [];
  const key=view==="map" ? JSON.stringify([version,portraitIcons]) : version;
  const now=performance.now();
  if(assetKeys[view]===key || assetLoads[view]?.key===key ||
     (assetChecks[view]?.key===key && now-assetChecks[view].at<3000))return;
  if(assetLoads[view])assetLoads[view].controller.abort();
  const controller=new AbortController(),entry={key,version,controller};
  assetLoads[view]=entry;assetChecks[view]={key,at:now};
  const prior=assetRevision();
  void loadGameAssets({view,portraitIcons,signal:controller.signal}).then(loaded=>{
    if(!loaded || assetLoads[view]!==entry)return;
    assetKeys[view]=key;
    if(assetRevision()!==prior && !document.hidden)render();
  }).catch(()=>{}).finally(()=>{if(assetLoads[view]===entry)assetLoads[view]=null;});
}

async function loadAtlas() {
  if(readingAtlas)return;
  readingAtlas=true;
  const wanted=state.mapRevision;
  const controller=new AbortController();
  const timeout=setTimeout(()=>controller.abort(),10000);
  try {
    const headers=atlasTag ? {"If-None-Match":atlasTag} : {};
    const response=await fetch("/atlas/index.json",{cache:"no-store",headers,signal:controller.signal});
    if(response.status===304){loadedMapRevision=wanted;return;}
    if (response.ok) {
      const tag=response.headers.get("ETag");
      if(tag && tag===atlasTag){loadedMapRevision=wanted;return;}
      const raw=await response.text();
      if(!tag && raw===lastAtlasDocument){loadedMapRevision=wanted;return;}
      const index=JSON.parse(raw);
      if(index.version===1 && index.regions){
        loadedMapRevision=wanted;
        atlasTag=tag;
        lastAtlasDocument=tag ? "" : raw;
        manifest.regions=index.regions;
        if(!document.hidden)render();
      }
    }
  } catch { /* The coordinate view remains usable while textures are unavailable. */ }
  finally {
    clearTimeout(timeout);
    readingAtlas=false;
    nextAtlasAttempt=loadedMapRevision===wanted ? 0 : performance.now()+3000;
  }
}

const liveMotionInterval=250, liveRestInterval=500, motionHold=2000, liveResumeGrace=1500;
let statusRequest=null, pollTimer=0, refreshOnReturn=false, pageInactive=false, statusSuspended=document.hidden;
let lastConfirmed=-Infinity, activeMotionUntil=-Infinity, statusFailures=0;
const statusVisible=()=>!pageInactive && !document.hidden;

function nextStatusDelay(now) {
  if(statusFailures)return Math.min(5000,600 * 2 ** Math.min(statusFailures-1,4));
  if(state.source==="live")return now<activeMotionUntil && routeView()!=="sheet" ? liveMotionInterval : liveRestInterval;
  return state.source==="waiting" ? 1500 : 2000;
}

function suspendStatus() {
  clearTimeout(pollTimer);
  statusRequest?.abort();
  if(statusSuspended)return;
  statusSuspended=true;
  map.suspend();
  characterSheet?.suspend();
}

function resumeStatus() {
  if(!statusVisible())return;
  clearTimeout(pollTimer);
  const wasSuspended=statusSuspended;
  statusSuspended=false;
  const expired=state.source==="live" && !disconnected && Date.now()-lastConfirmed>liveResumeGrace;
  if(expired)disconnected=true;
  if(wasSuspended || expired)render();
  if(statusRequest?.signal.aborted)refreshOnReturn=true;
  else if(!statusRequest)void poll();
}

document.addEventListener("visibilitychange",()=>{
  if(document.hidden)suspendStatus();else resumeStatus();
});
window.addEventListener("pagehide",()=>{pageInactive=true;suspendStatus();});
window.addEventListener("pageshow",event=>{
  const restored=pageInactive || event.persisted;
  pageInactive=false;
  if(restored)resumeStatus();
});
window.addEventListener("online",resumeStatus);
window.addEventListener("offline",()=>{
  if(!statusVisible())return;
  clearTimeout(pollTimer);
  statusRequest?.abort();
  statusFailures=Math.max(5,statusFailures);
  activeMotionUntil=-Infinity;
  if(!disconnected){disconnected=true;render();}
  pollTimer=window.setTimeout(poll,5000);
});

async function poll() {
  if(statusRequest || !statusVisible())return;
  if(state.source==="live" && !disconnected && Date.now()-lastConfirmed>5000){
    disconnected=true;render();
  }
  const controller=new AbortController(),started=performance.now();
  statusRequest=controller;
  let timedOut=false,reloading=false;
  const timer=setTimeout(()=>{timedOut=true;controller.abort();},4000);
  const previous=state, wasDisconnected=disconnected, previousError=statusError;
  try {
    let clockOnly=false, motionOnly=false;
    try {
      const reader=await statusReader;
      if(controller.signal.aborted)throw new Error("feed request aborted");
      let resp,next;
      if(reader){
        const read=await reader.read(stateURL,{signal:controller.signal});
        resp=read.response;next=read.data;
      }else{
        resp=await fetch(stateURL,{cache:"no-store",signal:controller.signal});
        if(resp.ok && resp.status!==204)next=await resp.json();
      }
      if(controller.signal.aborted)throw new Error("feed request aborted");
      if(resp.status===401){reloading=true;location.reload();return;}
      if(resp.status===404){
        statusError="This campaign is not registered in the local Camp Atlas launcher.";
        throw new Error("unknown campaign");
      }
      if(!next || (!resp.ok && resp.status!==304))throw new Error("feed unavailable");
      if(requestedCampaign && next.campaign!==requestedCampaign){
        statusError="Reopen Camp Atlas with the named campaign launcher.";
        throw new Error("wrong campaign");
      }
      statusError="";
      const session=next.snapshot?.sessionId ?? null;
      const changedSession=session!==oldSession;
      if(next.source==="live" && (previous.source!=="live" || changedSession ||
         partyCoordinatesChanged(previous.snapshot?.party,next.snapshot?.party))){
        activeMotionUntil=performance.now()+motionHold;
      }
      if(next.source!=="live")activeMotionUntil=-Infinity;
      if(previous!==next && lastView && !disconnected && !changedSession && next.snapshot &&
         sameFieldsExcept(previous,next,"updatedAt","snapshot") && sameFieldsExcept(previous.snapshot,next.snapshot,"sequence","party")){
        clockOnly=previous.snapshot.party===next.snapshot.party;
        motionOnly=!clockOnly && next.source==="live" && onlyPartyMoved(previous.snapshot.party,next.snapshot.party);
      }
      state=next;disconnected=false;lastConfirmed=Date.now();statusFailures=0;
      const playersChanged=previous.snapshot?.players!==next.snapshot?.players;
      if(changedSession || playersChanged || previous.source!==next.source || previous.campaign!==next.campaign){
        const wasSplit=screenFollow.split;
        screenFollow.update(next.snapshot,next.campaign,next.source==="live");
        if(changedSession){pinnedId=null;oldSession=session;selectLinkedMember(next.snapshot);}
        else if(!wasSplit && screenFollow.split)selectLinkedMember(next.snapshot);
      }
    }catch{
      if(controller.signal.aborted && !timedOut)return;
      disconnected=true;statusFailures++;
    }
    if(!statusVisible())return;
    if(!disconnected){
      loadPartyUI();refreshSavedMap();
      manifest.preparingRegions=state.preparingRegions;
      manifest.unavailableRegions=state.unavailableRegions;
      const now=performance.now();
      if(!readingAtlas && now>=nextAtlasAttempt && (state.mapRevision!==loadedMapRevision || now-lastAtlasCheck>30000)){
        lastAtlasCheck=now;
        void loadAtlas();
      }
    }
    if(disconnected!==wasDisconnected || statusError!==previousError)render();
    else if(clockOnly)advanceClockOnly();
    else if(previous!==state){if(!(motionOnly && advancePartyMovement()))render();}
    else if(!disconnected && sheetVisible())characterSheet?.refresh();
    if(!disconnected)syncAssets();
  }finally{
    clearTimeout(timer);
    statusRequest=null;
    if(statusVisible() && !reloading){
      clearTimeout(pollTimer);
      const now=performance.now(),interval=nextStatusDelay(now);
      const delay=state.source==="live" && !statusFailures ? Math.max(0,interval-(now-started)) : interval;
      pollTimer=window.setTimeout(poll,refreshOnReturn ? 0 : delay);
    }
    refreshOnReturn=false;
  }
}
if(routeView()==="atlas")render();
void poll();
