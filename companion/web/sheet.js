const array = value => Array.isArray(value) ? value : [];
const number = Number.isFinite;
const human = value => String(value || "").replace(/([a-z])([A-Z])/g,"$1 $2").replace(/_/g," ").trim();
const scores = [["STR","Strength"],["DEX","Dexterity"],["CON","Constitution"],["INT","Intelligence"],["WIS","Wisdom"],["CHA","Charisma"]];
// Slot groups follow the keyboard CharacterEquipmentTemplate bindings.
const armour = [["Helmet","helmet","Head"],["Cloak","cloak","Cloak"],["Breast","chest","Chest"],
  ["Gloves","gloves","Gloves"],["Boots","boots","Boots"],["Light Source","light-source","Light"]];
const accessories = [["Camp Clothes","camp-clothes","Camp clothes"],["Camp Footwear","camp-footwear","Camp shoes"],
  ["Underwear","underwear","Underwear"],["Amulet","amulet","Amulet"],["Ring","ring","Ring 1"],
  ["Ring 2","ring2","Ring 2"],["Instrument","instrument","Instrument"]];
const melee = [["Melee Main Hand","melee-main","Main hand"],["Melee Off Hand","melee-off","Off hand"]];
const ranged = [["Ranged Main Hand","ranged-main","Ranged main hand"],["Ranged Off Hand","ranged-off","Ranged off hand"]];
const equipmentSlots = [...armour,...accessories,...melee,...ranged];
const slotNames = Object.fromEntries(equipmentSlots.map(([key,,name])=>[key,name]));
const slotKey = name => String(name||"").replace(/[^a-z0-9]/gi,"").toLowerCase();
const slotKeys = new Map(equipmentSlots.flatMap(([key,slug,label])=>[key,slug,label].map(alias=>[slotKey(alias),key])));
for (const [alias,key] of Object.entries({hands:"Gloves",feet:"Boots",vanitybody:"Camp Clothes",vanityboots:"Camp Footwear",
  musicalinstrument:"Instrument",rangedmainweapon:"Ranged Main Hand",rangedoffhandweapon:"Ranged Off Hand",
  meleemainweapon:"Melee Main Hand",meleeoffhandweapon:"Melee Off Hand"})) slotKeys.set(alias,key);
const canonicalSlot = name => slotKeys.get(slotKey(name)) || name;
let art = {icons:{},portraits:{}};
let artVersion = 0;
let assetRequest=0,fullAssetRequest=0,mapAssetRequest=0;
let mapAssets,fullAssetTag,itemInfoCache=new WeakMap();
let renderRepertoire;
let repertoireReady;
const liveReaderReady=import("./live-data.js").then(module=>module.createLiveReader,()=>null);

function el(tag,style,text) {
  const node=document.createElement(tag);
  if (style) node.className=style;
  if (text!==undefined && text!==null) node.textContent=String(text);
  return node;
}

function assetURL(file) {
  return typeof file==="string" && /^[a-f0-9]{24,64}\.(png|webp|jpg)$/.test(file) ? "/assets/"+file : "";
}

const equalInputs = (previous,next) => previous && previous.length===next.length && next.every((value,i)=>value===previous[i]);
const equalFiles = (previous,next) => Object.keys(previous).length===Object.keys(next).length &&
  Object.keys(next).every(key=>previous[key]===next[key]);

function mergePortraitArt(base,light) {
  const icons={...base.icons};
  for(const key of light.requested){
    if(Object.hasOwn(light.icons,key))icons[key]=light.icons[key];
    else delete icons[key];
  }
  return {...base,portraits:light.portraits,icons};
}
const legacyFingerprints=new WeakMap();

function fingerprint(value) {
  if(value===null || typeof value!=="object")return JSON.stringify(value);
  if(!legacyFingerprints.has(value))legacyFingerprints.set(value,JSON.stringify(value));
  return legacyFingerprints.get(value);
}

function reuseEqual(previous,value) {
  return previous===value || (previous && value && fingerprint(previous)===fingerprint(value)) ? previous : value;
}

function shareLegacyDetail(previous,value) {
  if(!previous?.member || !value.member || previous.id!==value.id)return value;
  const member={...value.member};
  for(const field of ["classes","equipment","inventory","statuses","spells","repertoire"]){
    if(Object.hasOwn(member,field))member[field]=reuseEqual(previous.member[field],member[field]);
  }
  const result={...value,member};
  if(Object.hasOwn(result,"repertoire"))result.repertoire=reuseEqual(previous.repertoire,result.repertoire);
  return result;
}

const visibleDetailFields=["member","repertoire","refreshing","equipmentSource","equipmentAt","inventorySource","inventoryAt",
  "detailsSource","detailsAt","repertoireSource","repertoireAt"];
const sheetReadInterval=2000, savedSheetReadInterval=12000, sheetWarmupDuration=5000;

export async function loadGameAssets({view="sheet",portraitIcons=[],signal}={}) {
  const sequence=++assetRequest,options={cache:"no-cache",signal};
  let mapOnly=view==="map";
  const params=new URLSearchParams();
  if(mapOnly)for(const key of new Set(portraitIcons))if(typeof key==="string" && key)params.append("icon",key);
  let response=await fetch(mapOnly ? "/assets/map-index.json"+(params.size ? "?"+params : "") : "/assets/index.json",options);
  if(mapOnly && [400,404,405,414,501].includes(response.status)){
    mapOnly=false;response=await fetch("/assets/index.json",options);
  }
  if (!response.ok) return;
  const data=await response.json();
  if(signal?.aborted || data.version!==1 || !data.icons || !data.portraits)return;
  if(mapOnly){
    if(sequence<Math.max(mapAssetRequest,fullAssetRequest))return;
    mapAssetRequest=sequence;mapAssets={...data,requested:params.getAll("icon")};
    if(equalFiles(art.portraits,data.portraits) && mapAssets.requested.every(key=>art.icons[key]===data.icons[key]))return true;
    art=mergePortraitArt(art,mapAssets);
  }else{
    if(sequence<fullAssetRequest)return;
    fullAssetRequest=sequence;
    const tag=response.headers?.get("ETag");
    if(tag && tag===fullAssetTag)return true;
    fullAssetTag=tag;
    art=mapAssetRequest>sequence ? mergePortraitArt(data,mapAssets) : data;
  }
  itemInfoCache=new WeakMap();artVersion++;
  return true;
}

export function assetRevision() {return artVersion;}

export function portraitURL(member) {
  return assetURL(art.portraits?.[member.id] || art.icons?.[member.portraitIcon]);
}

export function artImage(src,style) {
  if (!src) return null;
  const img=el("img",style);
  img.alt=""; img.decoding="async"; img.src=src;
  return img;
}

function itemInfo(item) {
  const cached=itemInfoCache.get(item);
  if(cached)return cached;
  const template=art.templates?.[item.templateId] || {};
  const stats=art.items?.[item.statsId || template.statsId] || {};
  const matchingTemplate=!item.statsId || template.statsId===item.statsId ? template : {};
  const key=item.icon || template.iconKey || stats.iconKey;
  const value={
    icon:assetURL(art.icons?.[key]),
    name:item.name || template.name || stats.name || item.statsId || "Unnamed item",
    rarity:human([item.rarity,template.rarity,stats.rarity].find(value=>typeof value==="string" && value)),
    weight:template.weightKg ?? stats.weightKg,
    baseDamageDice:matchingTemplate.baseDamageDice ?? stats.baseDamageDice,
    baseDamageType:matchingTemplate.baseDamageType ?? stats.baseDamageType,
    baseArmorClass:matchingTemplate.baseArmorClass ?? stats.baseArmorClass,
    baseShieldArmorBonus:matchingTemplate.baseShieldArmorBonus ?? stats.baseShieldArmorBonus,
    weaponEnchantment:matchingTemplate.weaponEnchantment ?? stats.weaponEnchantment,
    effects:[item.effects,matchingTemplate.effects,stats.effects].find(rows=>
      Array.isArray(rows) && rows.some(row=>normalizeParagraph(row?.title))) || [],
    description:item.description || template.description || stats.description || ""
  };
  itemInfoCache.set(item,value);
  return value;
}

function itemLocation(item,locations,tab) {
  if (tab==="equipped") return slotNames[canonicalSlot(item.slot)] || human(item.slot) || "Equipped";
  const parent=locations.get(item.containerId);
  return parent ? "In "+itemInfo(parent).name : item.containerId ? "In a container" : "Backpack";
}

function detailDate(stamp) {
  const d=new Date(stamp || "");
  return Number.isFinite(d.getTime()) ? d.toLocaleString(undefined,{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"}) : "";
}

function normalizeParagraph(s) {
  // Data may contain Larian formatting tags. Render only text of resolved descriptions.
  if (typeof s!=="string" || /\[\d+\]|\{\d+\}/.test(s)) return "";
  return s.replace(/<br\s*\/?\s*>/gi,"\n").replace(/<[^>]*>/g,"").trim();
}

const itemEffectGroups = [
  ["Bonuses",["boost","bonus","modifier"]], ["Passives",["passive"]],
  ["Granted actions",["spell","action"]], ["Conditions",["status","condition"]],
  ["On use",["use"]], ["Other effects",[]]
];
const itemEffectKind = new Map(itemEffectGroups.flatMap(([label,kinds])=>kinds.map(kind=>[kind,label])));
const effectGroup = kind=>itemEffectKind.get(typeof kind==="string" ? kind.toLowerCase() : "") || "Other effects";
const scopeLine=/^(?:while equipped(?: in the (?:main|off) hand)?|while carried|on use|on throw|for playable characters|(?:consumed|reusable) on use)\.?$/i;
const textParagraphs = value=>normalizeParagraph(value).split(/\n\s*\n/).map(text=>text.trim()).filter(Boolean);

function signedBonus(value) {return number(value) && value!==0 ? (value>0 ? "+" : "")+value : null;}

function baseItemProperties(info) {
  const damage=info.baseDamageDice ? [info.baseDamageDice,human(info.baseDamageType)].filter(Boolean).join(" ") : null;
  const armour=number(info.baseArmorClass) && info.baseArmorClass>0 ? info.baseArmorClass : null;
  const shield=number(info.baseShieldArmorBonus) && info.baseShieldArmorBonus>0 ? signedBonus(info.baseShieldArmorBonus) : null;
  const enchantment=signedBonus(info.weaponEnchantment);
  return [["Base damage",damage],["Base armour class",armour],["Shield AC bonus",shield],
    ["Weapon enchantment",enchantment]];
}

function renderItemProperties(rows,style) {
  const details=el("dl",style);
  for(const [label,value] of rows){
    if(value!==undefined && value!==null && value!=="")details.append(el("dt","",label),el("dd","",value));
  }
  return details.childNodes.length ? details : null;
}

function renderItemEffects(effects,enchantment) {
  const seen=new Set(),groups=new Map();
  for(const row of array(effects)){
    const title=normalizeParagraph(row?.title);
    if(!title)continue;
    const paragraphs=textParagraphs(row.description);
    const label=title.toLowerCase()==="magical weapon" ? "Other effects" : effectGroup(row.kind);
    const scope=[...new Set([...textParagraphs(row.scope),...paragraphs.filter(text=>scopeLine.test(text))])]
      .filter(text=>text.replace(/\.$/,"").toLowerCase()!==label.toLowerCase());
    const formula=normalizeParagraph(row.formula);
    const description=[...new Set(paragraphs.filter(text=>!scopeLine.test(text) && text!==title && text!==formula))];
    if(!formula && !description.length && scopeLine.test(title))continue;
    if(enchantment && label==="Bonuses" && title.toLowerCase()===enchantment+" weapon enchantment" &&
       !formula && !description.length && scope.every(text=>/^while equipped\.?$/i.test(text)))continue;
    const identity=JSON.stringify([label,title,formula,description,scope]);
    if(seen.has(identity))continue;
    seen.add(identity);
    if(!groups.has(label))groups.set(label,[]);
    groups.get(label).push({title,formula,description,scope});
  }
  if(!groups.size)return null;
  const view=el("div","item-effects");
  for(const [label] of itemEffectGroups){
    const rows=groups.get(label);
    if(!rows)continue;
    const section=el("section","item-effect-group");
    section.append(el("h3","item-effect-heading",label));
    const sharedScope=rows.length>1 ? rows[0].scope.filter(text=>rows.every(row=>row.scope.includes(text))) : [];
    if(sharedScope.length)section.append(el("p","item-effect-scope item-effect-context",sharedScope.join(" ")));
    const list=el("ul","item-effect-list");
    for(const {title,formula,description,scope} of rows){
      const row=el("li","item-effect");row.append(el("strong","item-effect-title",title));
      if(formula && formula!==title)row.append(el("p","item-effect-formula",formula));
      for(const paragraph of description)row.append(el("p","item-effect-description",paragraph));
      const individualScope=scope.filter(text=>!sharedScope.includes(text));
      if(individualScope.length)row.append(el("p","item-effect-scope",individualScope.join(" ")));
      list.append(row);
    }
    section.append(list);view.append(section);
  }
  return view;
}

export function nativeDescription(kind,keys) {
  const group=art.descriptions?.[kind];
  if(!group)return null;
  for(const key of Array.isArray(keys)?keys:[keys]){
    if(!key || !Object.hasOwn(group,key))continue;
    const row=group[key];
    const description=normalizeParagraph(typeof row==="string"?row:row?.description);
    if(description)return {key,title:row?.name || "",description,icon:assetURL(art.icons?.[row?.iconKey])};
  }
  return null;
}

let nativeTooltip;

export function bindNativeTooltip(anchor,data,options={}) {
  nativeTooltip ??= new NativeTooltip();
  nativeTooltip.bind(anchor,{...data,description:normalizeParagraph(data.description)},options);
}

export function refreshNativeTooltips(scope) { nativeTooltip?.refresh(scope); }

export function dismissNativeTooltip(scope) {
  if(!scope || nativeTooltip?.isIn(scope))nativeTooltip?.dismiss();
}

class NativeTooltip {
  constructor() {
    this.panel=el("section","item-preview native-tooltip");
    this.panel.id="sheet-item-preview";
    this.panel.hidden=true;
    document.body.append(this.panel);
    this.panel.addEventListener("pointerenter",()=>{this.stopOpening();this.stopClosing();});
    this.panel.addEventListener("pointerleave",()=>this.closeAfterHover());
    document.addEventListener("pointerdown",e=>{
      if(!this.active?.pinned || this.panel.contains(e.target) || e.target.closest?.("[data-native-tooltip]"))return;
      const nextFocus=e.target.closest?.("a[href], button, input, select, textarea, summary, [tabindex='0']");
      this.dismiss(!nextFocus && this.panel.contains(document.activeElement));
    },{capture:true});
    document.addEventListener("keydown",e=>{
      if(e.key!=="Escape" || !this.active)return;
      e.preventDefault(); e.stopPropagation();
      this.dismiss(this.active.pinned);
    });
    const moved=()=>this.schedulePosition();
    window.addEventListener("scroll",moved,{capture:true,passive:true});
    window.addEventListener("resize",moved,{passive:true});
    window.visualViewport?.addEventListener("resize",moved,{passive:true});
    window.visualViewport?.addEventListener("scroll",moved,{passive:true});
  }

  bind(anchor,data,{key="",scope=document.body,viewport,fallbackFocus,inspect=true,available}={}) {
    const entry={anchor,data,key,scope,viewport,fallbackFocus,inspect,available};
    anchor.dataset.nativeTooltip=key;
    if(inspect){
      anchor.setAttribute("aria-haspopup","dialog");
      anchor.setAttribute("aria-controls",this.panel.id);
      anchor.setAttribute("aria-expanded","false");
      anchor.addEventListener("click",()=>{
        if(this.active?.pinned && this.active.anchor===anchor){this.dismiss(true);return;}
        this.open(entry,true);
      });
    }
    anchor.addEventListener("pointerenter",event=>{
      if(event.pointerType!=="mouse" || this.active?.pinned)return;
      this.stopOpening();this.stopClosing();
      if(this.active?.anchor!==anchor){
        this.opening={anchor,timer:setTimeout(()=>{this.opening=null;this.open(entry,false);},170)};
      }
    });
    anchor.addEventListener("pointerleave",()=>{
      if(this.opening?.anchor===anchor)this.stopOpening();
      this.closeAfterHover();
    });
    anchor.addEventListener("focus",()=>{
      if(this.skipFocus===anchor || this.active?.pinned || !anchor.matches(":focus-visible"))return;
      this.open(entry,false);
    });
    anchor.addEventListener("blur",()=>{
      if(this.active?.anchor===anchor && !this.active.pinned && !anchor.matches(":hover"))this.closeAfterHover();
    });
  }

  isIn(scope) {
    return [this.active,this.opening].some(entry=>entry &&
      (entry.scope===scope || scope.contains(entry.scope || entry.anchor)));
  }

  stopOpening() {clearTimeout(this.opening?.timer);this.opening=null;}
  stopClosing() {clearTimeout(this.closing);this.closing=null;}

  closeAfterHover() {
    if(!this.active || this.active.pinned)return;
    this.stopClosing();
    this.closing=setTimeout(()=>{
      if(this.active && !this.active.anchor?.matches(":hover, :focus-visible") && !this.panel.matches(":hover"))this.dismiss();
    },180);
  }

  relation(entry,show) {
    const anchor=entry.anchor;
    if(!anchor)return;
    if(entry.inspect)anchor.setAttribute("aria-expanded",String(show && entry.pinned));
    const descriptions=(anchor.getAttribute("aria-describedby") || "").split(/\s+/).filter(id=>id && id!==this.panel.id);
    if(show && !entry.pinned)descriptions.push(this.panel.id);
    if(descriptions.length)anchor.setAttribute("aria-describedby",descriptions.join(" "));
    else anchor.removeAttribute("aria-describedby");
  }

  focus(anchor) {
    if(!anchor?.isConnected)return;
    this.skipFocus=anchor;
    anchor.focus({preventScroll:true});
    this.skipFocus=null;
  }

  dismiss(restore=false) {
    this.stopOpening();this.stopClosing();
    if(!this.active)return;
    const entry=this.active;
    this.active=null;
    this.relation(entry,false);
    this.panel.hidden=true;
    if(restore)this.focus(entry.anchor?.isConnected ? entry.anchor :
      (typeof entry.fallbackFocus==="function" ? entry.fallbackFocus() : entry.fallbackFocus) ||
      entry.scope.querySelector("summary, button, [tabindex='0']"));
  }

  open(entry,pinned) {
    if(!entry.anchor.isConnected || (entry.available && !entry.available()))return;
    if(!pinned && this.active?.pinned)return;
    this.dismiss();
    this.active={...entry,pinned,keyboardFocus:entry.anchor.matches(":focus-visible"),rect:entry.anchor.getBoundingClientRect()};
    const {title,description,icon,rarity,count,itemEffects,itemProperties,itemEnchantment}=entry.data;
    const detail=entry.data.detail || entry.data.subtitle;
    this.panel.dataset.pinned=String(pinned);
    this.panel.dataset.rarity=rarityKey(rarity || "");
    this.panel.dataset.compact=String(!entry.inspect);
    this.panel.setAttribute("role",pinned?"dialog":"tooltip");
    if(pinned)this.panel.setAttribute("aria-labelledby","native-tooltip-title");
    else this.panel.removeAttribute("aria-labelledby");
    const header=el("div","preview-heading");
    if(icon)header.append(itemImage({icon},{count},"preview-thumb"));
    const copy=el("div","preview-copy");
    const name=el("strong","",title);name.id="native-tooltip-title";
    copy.append(name);
    if(detail)copy.append(el("small","",detail));
    if(rarity)copy.append(el("span","item-rarity",rarity));
    header.append(copy);
    let close;
    if(pinned){
      close=el("button","native-tooltip-close","Close");close.type="button";
      close.addEventListener("click",()=>this.dismiss(true));header.append(close);
    }
    this.panel.replaceChildren(header);
    const effects=itemEffects?.length ? renderItemEffects(itemEffects,itemEnchantment) : null;
    const properties=itemProperties && renderItemProperties(itemProperties,"preview-item-properties item-base-properties");
    const hasMechanics=Boolean(effects || properties);
    this.panel.dataset.itemMechanics=String(hasMechanics);
    const content=hasMechanics ? el("div","preview-item-content bg3-scrollport") : this.panel;
    if(properties)content.append(properties);
    if(effects)content.append(effects);
    if(hasMechanics)this.panel.append(content);
    if(description){
      const text=el("p",hasMechanics ? "preview-description item-lore" : "preview-description",description);
      text.id="native-tooltip-description";
      content.append(text);
    }
    if(pinned && description)this.panel.setAttribute("aria-describedby","native-tooltip-description");
    else this.panel.removeAttribute("aria-describedby");
    this.panel.hidden=false;
    this.relation(this.active,true);
    this.position();
    close?.focus({preventScroll:true});
  }

  refresh(scope) {
    const entry=this.active;
    if(!entry || (entry.scope!==scope && !scope.contains(entry.scope)))return;
    if(!entry.anchor?.isConnected){
      const updated=entry.key && Array.from(entry.scope.querySelectorAll("[data-native-tooltip]"))
        .find(anchor=>anchor.dataset.nativeTooltip===entry.key);
      if(!updated && !entry.pinned){this.dismiss();return;}
      this.relation(entry,false);
      entry.anchor=updated || null;
      this.relation(entry,true);
      if(updated && !entry.pinned && entry.keyboardFocus && document.activeElement===document.body)this.focus(updated);
    }
    this.schedulePosition();
  }

  schedulePosition() {
    if(!this.active || this.frame)return;
    this.frame=requestAnimationFrame(()=>{this.frame=0;this.position();});
  }

  position() {
    const entry=this.active;
    if(!entry)return;
    const view=window.visualViewport,gap=8;
    const x0=view?.offsetLeft || 0,y0=view?.offsetTop || 0;
    const width=view?.width || window.innerWidth,height=view?.height || window.innerHeight;
    const right=x0+width-gap,bottom=y0+height-gap;
    this.panel.style.setProperty("--native-tooltip-width",Math.max(0,width-2*gap)+"px");
    this.panel.style.setProperty("--native-tooltip-height",Math.max(0,height-2*gap)+"px");
    if(entry.anchor?.isConnected)entry.rect=entry.anchor.getBoundingClientRect();
    const rect=entry.rect;
    const clip=entry.viewport?.getBoundingClientRect();
    if(!entry.pinned && clip && (rect.bottom<=clip.top || rect.top>=clip.bottom ||
      rect.right<=clip.left || rect.left>=clip.right)){this.dismiss();return;}
    if(!entry.pinned && (rect.bottom<y0 || rect.top>bottom || rect.right<x0 || rect.left>right)){this.dismiss();return;}
    const w=this.panel.offsetWidth,h=this.panel.offsetHeight;
    const fitsRight=rect.right+gap+w<=right,fitsLeft=rect.left-gap-w>=x0+gap;
    const below=bottom-rect.bottom,above=rect.top-y0;
    const x=fitsRight ? rect.right+gap : fitsLeft ? rect.left-gap-w : rect.left;
    const y=fitsRight || fitsLeft ? rect.top : below>=h+gap || below>=above ? rect.bottom+gap : rect.top-h-gap;
    this.panel.style.left=Math.max(x0+gap,Math.min(x,right-w))+"px";
    this.panel.style.top=Math.max(y0+gap,Math.min(y,bottom-h))+"px";
    const text=this.panel.querySelector(".preview-description");
    if(text && entry.pinned && text.scrollHeight>text.clientHeight)text.tabIndex=0;
    else text?.removeAttribute("tabindex");
  }
}

function rarityKey(rarity) {
  const key=rarity.toLowerCase().replace(/[^a-z]/g,"");
  return key==="storyitem" || key==="quest" ? "story" : key;
}

function itemImage(info,item,style) {
  const image=el("span",style);
  const icon=artImage(info.icon,"item-art");
  if(icon){icon.loading="lazy";image.append(icon);}
  else image.append(el("span","inventory-text-icon",info.name));
  if(number(item.count) && item.count>1)image.append(el("span","stack-count",item.count));
  return image;
}

function equipmentCopy(location,name) {
  const copy=el("span","equipment-copy");
  copy.setAttribute("aria-hidden","true");
  if(location!==name)copy.append(el("span","equipment-label",location));
  if(name)copy.append(el("span","equipment-name",name));
  return copy;
}

function containerTrail(id,locations) {
  const path=[];
  const seen=new Set();
  while(id && locations.has(id) && !seen.has(id)) {
    seen.add(id);
    const parent=locations.get(id);
    path.unshift(parent);
    id=parent.containerId;
  }
  return path;
}

function viewableItem(item,index) {
  return item.id || item.entityId || item.slot || String(index);
}

const bagCategories = [
  ["equipment","Equipment"],["potions","Potions"],["scrolls","Scrolls"],["arrows","Arrows"],
  ["throwables","Throwables"],["camp-supplies","Camp Supplies"],["weapons","Weapons"],
  ["common","Common"],["uncommon","Uncommon"],["rare","Rare"],["very-rare","Very Rare"],["legendary","Legendary"]
];
const bagRarities = new Set(["common","uncommon","rare","veryrare","legendary"]);
const bagSorts = [
  ["","Backpack order"],["pickupOrder","Latest"],["value","Value"],["weight","Weight"],["typeOrder","Type"]
];

function bagRows(items,locations,parents) {
  const repeats=new Map();
  const paths=new Map();
  return items.map(item=>{
    const info=itemInfo(item);
    const identity=item.id || item.entityId;
    const base=identity ? "id:"+identity : "stack:"+JSON.stringify([item.templateId,item.statsId,info.name,item.icon,item.containerId]);
    const nth=(repeats.get(base) || 0)+1;
    repeats.set(base,nth);
    const rarity=rarityKey(info.rarity);
    const categories=new Set(array(item.categories));
    if(item.category)categories.add(item.category);
    if(bagRarities.has(rarity))categories.add(rarity==="veryrare" ? "very-rare" : rarity);
    const location=itemLocation(item,locations,"backpack");
    const container=Boolean(item.isContainer || parents.has(item.id));
    if(!paths.has(item.containerId))paths.set(item.containerId,containerTrail(item.containerId,locations));
    return {item,key:base+":"+nth,name:info.name.toLocaleLowerCase(),categories,
      path:paths.get(item.containerId),location,container};
  });
}

export class CharacterSheet {
  constructor(root,onDetailChange) {
    this.root=root;
    this.onDetailChange=onDetailChange;
    this.mode="equipped"; this.key=""; this.nextRead=0;
    this.focus=null; this.data=null; this.request=null;
    this.container=null; this.cursor={};
    this.bagCategory="";this.bagSort="";this.bagRows=[];this.bagRanks=new Map();this.bagMounted=new Map();
    this.stats=el("div","sheet-summary");
    this.vitalSlot=el("div","vital-slot");
    this.vitals=el("dl","vitals character-vitals");
    this.vitals.setAttribute("aria-label","Character vitals");
    this.vitalValues=[["hp","Hit points"],["ac","Armour class"],["level","Level"]].map(([key,label])=>{
      const box=el("div","vital vital-"+key);
      const value=el("dd","vital-value");
      box.append(el("dt","vital-label",label),value);
      this.vitals.append(box);
      return value;
    });
    this.healthTrack=el("span","vital-health-track");
    this.healthTrack.setAttribute("aria-hidden","true");
    this.vitalValues[0].parentElement.append(this.healthTrack);
    this.vitalSlot.append(this.vitals);
    this.effects=el("div","sheet-effects");
    this.repertoire=el("div","sheet-repertoire");
    this.block=el("section","sheet-block item-block");
    this.tabs=el("div","item-tabs");this.tabs.setAttribute("role","group");this.tabs.setAttribute("aria-label","Item collection");
    this.gearButton=el("button","","Equipment");this.bagButton=el("button","","Backpack");
    for(const [button,mode] of [[this.gearButton,"equipped"],[this.bagButton,"backpack"]]){
      button.type="button";button.onclick=()=>this.showMode(mode);
      button.setAttribute("aria-controls","inventory-"+mode);
      this.tabs.append(button);
    }
    const parts=(mode,title,grid)=>{
      const section=el("section","inventory-pane inventory-"+mode);
      section.id="inventory-"+mode;
      const head=el("div","items-head");
      const heading=el("h2","inventory-pane-title",title);
      const count=el("small","pane-count");count.setAttribute("aria-hidden","true");heading.append(" ",count);
      heading.id=section.id+"-title";heading.tabIndex=-1;
      section.setAttribute("aria-labelledby",heading.id);
      const source=el("span","detail-source");
      head.append(heading,source);
      const list=el("div","item-list "+grid);
      list.addEventListener("keydown",e=>this.navigateItems(e,list));
      section.append(head);
      return {section,list,source,heading,count};
    };
    this.panes={
      equipped:parts("equipped","Equipment","gear-grid"),
      backpack:parts("backpack","Backpack","bag-grid")
    };
    this.search=el("input","item-search");this.search.type="search";this.search.placeholder="Search";
    this.search.setAttribute("aria-label","Search backpack");this.search.oninput=()=>this.updateBackpack(true);
    const searchBox=el("div","bag-search");
    searchBox.append(this.search);
    this.clearBag=el("button","bag-clear");this.clearBag.type="button";
    this.clearBag.setAttribute("aria-label","Clear backpack search and filter");
    this.clearBag.onclick=()=>{
      this.search.value="";this.bagCategory="";
      this.search.focus({preventScroll:true});this.updateBackpack(true);
    };
    searchBox.append(this.clearBag);
    this.categoryMenu=this.makeBagMenu("filter","Filter","Suggested Filters");
    this.sortMenu=this.makeBagMenu("sort","Sort","Sort by");
    this.bagControls=el("div","bag-controls");
    this.bagControls.append(searchBox,this.categoryMenu.details,this.sortMenu.details);
    document.addEventListener("pointerdown",event=>{
      for(const {details} of [this.categoryMenu,this.sortMenu]){
        if(details.open && !details.contains(event.target))details.open=false;
      }
    });
    this.crumbs=el("nav","inventory-breadcrumbs");
    this.crumbs.setAttribute("aria-label","Backpack location");
    this.summary=el("p","item-count bag-summary");this.summary.id="backpack-summary";
    this.summary.setAttribute("aria-live","polite");
    const bag=this.panes.backpack.list;
    bag.classList.add("bg3-scrollport");
    bag.setAttribute("role","group");bag.setAttribute("aria-label","Backpack item stacks");
    bag.setAttribute("aria-describedby",this.summary.id);
    bag.setAttribute("aria-description","Use arrow keys, Home or End to move between item stacks.");
    this.bagWindow=el("div","bag-window");
    this.bagGauge=el("span","bag-gauge");this.bagGauge.setAttribute("aria-hidden","true");
    this.bagWindow.append(this.bagGauge);
    bag.append(this.bagWindow);
    bag.addEventListener("scroll",()=>this.scheduleBagViewport(),{passive:true});
    bag.addEventListener("focusout",()=>this.scheduleBagViewport());
    this.bagObserver=new ResizeObserver(()=>this.scheduleBagViewport());
    this.bagObserver.observe(bag);
    this.panes.equipped.section.append(this.panes.equipped.list);
    this.panes.backpack.section.append(this.crumbs,this.bagControls,bag,this.summary);
    const pair=el("div","inventory-panes");
    pair.append(this.panes.equipped.section,this.panes.backpack.section);
    this.block.append(this.tabs,pair);
    this.showMode(this.mode);
    this.dialog=el("dialog","item-dialog");this.dialog.setAttribute("aria-labelledby","item-title");
    this.dialog.addEventListener("click",e=>{if(e.target===this.dialog)this.dialog.close();});
    this.dialog.addEventListener("close",()=>{
      const origin=this.dialogItem;
      this.dialogItem=null;
      if(origin) this.restoreItemFocus(origin.mode,origin.key);
    });
    this.root.replaceChildren(this.block,this.stats,this.effects,this.repertoire,this.dialog);
    repertoireReady ??= import("./repertoire.js").then(module=>renderRepertoire=module.renderRepertoire,()=>null);
    void repertoireReady.then(render=>{if(render && this.key)this.paint();});
  }

  show(focus,source,stamp,session,campaign,disconnected=false) {
    if(!this.key || source!==this.source || campaign!==this.campaign || session!==this.session || focus.id!==this.focus?.id){
      const key=JSON.stringify([campaign,session,focus.id,source]);
      const owner=JSON.stringify([campaign,focus.id]);
      if(owner===this.owner && session===this.session){
        this.resetReader();
      }else{
        this.hide(owner!==this.owner);
        this.data=null;
        this.search.value="";this.container=null;this.cursor={};this.bagCategory="";this.bagSort="";
        this.categoryMenu.details.open=false;this.sortMenu.details.open=false;
        this.bagReset=true;
        this.statsInput=null;this.gearInput=null;this.backpackInput=null;this.effectInput=null;this.repertoireInput=null;
      }
      this.owner=owner;this.session=session;this.key=key;this.nextRead=0;
    }
    this.focus=focus;this.source=source;this.stamp=stamp;this.campaign=campaign;this.disconnected=disconnected;
    if(disconnected)this.suspend();
    this.paint();
    this.refresh();
  }

  refresh(stamp=this.stamp) {
    this.stamp=stamp;
    if(this.key && !this.disconnected && !this.request && !globalThis.document?.hidden && performance.now()>=this.nextRead){
      void this.read(this.key);
    }
  }

  suspend() {
    this.request?.abort();this.request=null;this.nextRead=0;
    this.warmupStarted=null;
    this.detailsNeedConfirmation=this.data?.source==="live";
  }

  hide(closeDescriptions=true) {
    this.resetReader();this.key="";
    if(closeDescriptions && this.stats.parentElement!==this.root)dismissNativeTooltip(this.stats);
    dismissNativeTooltip(closeDescriptions ? this.root : this.block);this.dialogItem=null;
    if(this.dialog.open)this.dialog.close();
  }

  placeSummary(host,vitalsHost) {
    if(this.stats.parentElement!==(host || this.root)){
      dismissNativeTooltip(this.stats);
      if(host)host.append(this.stats);
      else this.block.after(this.stats);
    }
    const target=vitalsHost || this.vitalSlot;
    if(this.vitals.parentElement!==target)target.append(this.vitals);
  }

  resetReader() {
    this.suspend();
    this.reader?.reset();this.reader=null;
  }

  async read(key) {
    const controller=new AbortController();
    this.request=controller;
    const query=new URLSearchParams({id:this.focus.id});
    if(this.campaign)query.set("campaign",this.campaign);
    const timer=setTimeout(()=>controller.abort(),5000);
    let delay=this.source==="live" ? sheetReadInterval : savedSheetReadInterval, confirmed=false;
    try {
      const createReader=await liveReaderReady;
      if(this.request!==controller)return;
      if(createReader && !this.reader)this.reader=createReader();
      const url="/api/character?"+query;
      const options={signal:controller.signal};
      let result;
      if(this.reader)result=await this.reader.read(url,options);
      else{
        const response=await fetch(url,{...options,cache:"no-store"});
        result={response,data:response.ok ? await response.json() : null,changed:true};
      }
      if(controller.signal.aborted || this.request!==controller || this.key!==key)return;
      const {response,data,changed}=result;
      if(response.status===401){location.reload();return;}
      if((!response.ok && response.status!==304) || !data || data.id!==this.focus.id || data.source!==this.source)return;
      confirmed=true;
      if(this.source==="live" && data.refreshing===true && !globalThis.document?.hidden){
        const now=performance.now();
        this.warmupStarted ??= now;
        const elapsed=now-this.warmupStarted;
        const retry=elapsed<1000 ? 250 : elapsed<2500 ? 500 : 1000;
        if(elapsed+retry<=sheetWarmupDuration)delay=retry;
      }else if(data.refreshing!==true){
        this.warmupStarted=null;
      }
      const reconfirmed=this.detailsNeedConfirmation;
      this.detailsNeedConfirmation=false;
      if(!changed && this.data){
        if(reconfirmed && !globalThis.document?.hidden)this.paint();
        return;
      }
      const previous=this.data;
      this.data=this.reader ? data : shareLegacyDetail(previous,data);
      if(!globalThis.document?.hidden && (reconfirmed || !previous || visibleDetailFields.some(field=>previous[field]!==this.data[field]))){
        this.paint();
        this.onDetailChange?.();
      }
    } catch {
      // Keep the live vitals. Any retained bag snapshot has its own source and timestamp.
    } finally {
      clearTimeout(timer);
      if(this.request===controller){
        this.request=null;this.nextRead=performance.now()+delay;
        if(!confirmed && !this.detailsNeedConfirmation && this.data?.source==="live"){
          this.detailsNeedConfirmation=true;
          if(!globalThis.document?.hidden)this.paint();
        }
      }
    }
  }

  paint() {
    const p=this.focus;
    if(!p)return;
    const full=this.data?.member;
    const classesData=full?.classes || reuseEqual(this.statsInput?.[1],p.classes);
    const statsInput=[p.id,classesData,artVersion,...scores.map(([key])=>p.abilities?.[key])];
    if(!equalInputs(this.statsInput,statsInput)){
      this.statsInput=statsInput;
      const classes=el("div","class-line");
      for(const c of array(classesData)){
        const native=nativeDescription("subclasses",c.subclass) || nativeDescription("classes",[c.subclass,c.name]);
        const row=el(native ? "button" : "span",native ? "sheet-class native-description-trigger" : "sheet-class");
        const icon=assetURL(art.icons?.[art.classIcons?.[c.name]]);
        const image=artImage(icon,"class-art");
        if(image)row.append(image);
        row.append(el("span","",human(c.name)+(number(c.level) ? " "+c.level : "")+(c.subclass ? " · "+human(c.subclass) : "")));
        if(native){
          row.type="button";
          bindNativeTooltip(row,{...native,title:native.title || human(native.key),icon:native.icon || icon},
            {key:[p.id,"class",c.name,c.subclass].join(":"),scope:this.stats});
        }
        classes.append(row);
      }
      const section=el("section","sheet-block sheet-abilities");
      section.append(el("h2","","Ability scores"));
      const grid=el("div","ability-grid");
      for(const [key,label] of scores){
        const native=nativeDescription("abilities",key),score=p.abilities?.[key];
        const a=el(native ? "button" : "div",native ? "ability native-description-trigger" : "ability");
        const icon=assetURL(art.icons?.[art.abilityIcons?.[key]]);
        a.setAttribute("aria-label",label+" "+(score??"unavailable"));
        if(!native)a.title=label;
        const reading=el("span","ability-reading");
        const image=artImage(icon,"ability-art");
        if(image){
          image.addEventListener("error",()=>image.remove(),{once:true});
          reading.append(image);
        }
        reading.append(el("strong","ability-value",score??"—"));
        a.append(reading,el("span","ability-name",label));
        if(native){
          a.type="button";
          bindNativeTooltip(a,{...native,title:native.title || label,icon:native.icon || icon,detail:number(score)?"Score "+score:""},
            {key:[p.id,"ability",key].join(":"),scope:this.stats});
        }
        grid.append(a);
      }
      section.append(grid);
      this.stats.replaceChildren(...(classes.childNodes.length?[classes]:[]),this.vitalSlot,section);
      refreshNativeTooltips(this.stats);
    }
    const vitalsInput=[p.hp,p.maxHp,p.ac,p.level];
    if(!equalInputs(this.vitalsInput,vitalsInput)){
      this.vitalsInput=vitalsInput;
      const hp=number(p.hp) ? String(p.hp)+(number(p.maxHp) ? " / "+p.maxHp : "") : "—";
      [hp,p.ac,p.level].forEach((value,i)=>{
        const text=String(value??"—"),node=this.vitalValues[i];
        if(node.textContent!==text)node.textContent=text;
        if(text==="—"){
          node.title="Unavailable in this snapshot";
          node.setAttribute("aria-label",node.title);
        }else if(node.title){
          node.removeAttribute("title");
          node.removeAttribute("aria-label");
        }
      });
      const known=number(p.hp) && number(p.maxHp) && p.maxHp>0;
      this.healthTrack.hidden=!known;
      if(known)this.healthTrack.style.setProperty("--hp-fill",Math.min(100,Math.max(0,100*p.hp/p.maxHp))+"%");
    }
    const equipment=this.equipmentState();
    const gearInput=[equipment.items,artVersion];
    if(!equalInputs(this.gearInput,gearInput)){
      this.gearInput=gearInput;this.updateEquipment(equipment.items);
    }
    const backpackInput=[full?.inventory,full?.inventoryAvailable,full?.inventoryTruncated,this.readingBackpack(full),artVersion];
    if(!equalInputs(this.backpackInput,backpackInput)){
      this.backpackInput=backpackInput;this.updateBackpack();
    }
    this.showSource(equipment);
    const detailSource=this.observedSource(this.data?.detailsSource,true);
    const readingConditions=!this.disconnected && this.data?.refreshing===true && !detailSource;
    const effectInput=[full?.statuses,full?.statusesTruncated,detailSource,
      detailSource==="sampled" ? this.data.detailsAt : null,readingConditions,artVersion];
    if(!equalInputs(this.effectInput,effectInput)){
      this.effectInput=effectInput;this.renderEffects(full || {},readingConditions);
    }
    const repertoire=full?.repertoire || this.data?.repertoire;
    const repertoireSource=this.observedSource(this.data?.repertoireSource,true) ||
      (repertoire ? "sampled" : detailSource || (this.data?.source==="save" ? "save" : undefined));
    const repertoireStamp=repertoireSource==="sampled" ?
      (repertoire ? this.data?.repertoireAt : this.data?.detailsAt) : null;
    const readingRepertoire=!this.disconnected && (!this.data ||
      this.data.refreshing===true && !repertoire && !full?.spells?.length);
    const repertoireInput=[this.owner,repertoire,full?.spells,full?.spellsTruncated,
      repertoireSource,repertoireStamp,readingRepertoire,artVersion];
    if(renderRepertoire && !equalInputs(this.repertoireInput,repertoireInput)){
      this.repertoireInput=repertoireInput;
      renderRepertoire(this.repertoire,{repertoire,spells:full?.spells,spellsTruncated:full?.spellsTruncated},{
        key:this.owner,source:repertoireSource,stamp:repertoireStamp,pending:readingRepertoire,artVersion,
        resolveIcon:key=>assetURL(art.icons?.[key]),
        resolveDescription:row=>nativeDescription("spells",[row.id,row.origin]),
        bindTooltip:bindNativeTooltip,refreshTooltips:refreshNativeTooltips
      });
    }
  }

  observedSource(source,retained=false) {
    return source==="live" && (this.disconnected || this.source!=="live" || retained && this.detailsNeedConfirmation) ? "sampled" : source;
  }

  equipmentState() {
    const d=this.data;
    if(d?.equipmentSource!=="pending" && Array.isArray(d?.member?.equipment)){
      const source=this.observedSource(d.equipmentSource || (d.source==="save" ? "save" : "sampled"),true);
      return {items:d.member.equipment,source,stamp:d.equipmentAt ?? (source==="save" ? d.updatedAt : null)};
    }
    const items=reuseEqual(this.gearInput?.[0],this.focus?.equipment);
    if(Array.isArray(items) && (items.length || this.source==="save")){
      return {items,source:this.source==="save" ? "save" : "sampled",stamp:this.source==="save" ? this.stamp : null};
    }
    const pending=this.source==="live" && !this.disconnected &&
      (!d || d.equipmentSource==="pending" || d.refreshing===true && !d.equipmentSource);
    return {source:pending ? "pending" : "unavailable"};
  }

  readingBackpack(member=this.data?.member) {
    return !Array.isArray(member?.inventory) && member?.inventoryAvailable!==true && !this.disconnected &&
      (!this.data || this.data.refreshing===true && !this.data.inventorySource);
  }

  showSource(equipment=this.equipmentState()) {
    const d=this.data;
    const inventorySource=this.observedSource(d?.inventorySource,true);
    const groups=[
      [this.panes.equipped.source,equipment.source,equipment.stamp],
      [this.panes.backpack.source,inventorySource,d?.inventoryAt ?? (inventorySource==="save" ? d.updatedAt : null)]
    ];
    const input=groups.flatMap(([,source,stamp])=>[source,source==="live" ? null : stamp]);
    if(equalInputs(this.sourceInput,input))return;
    this.sourceInput=input;
    for(const [label,source,stamp] of groups) {
      const time=stamp ? detailDate(stamp) : "";
      const text=source==="live" ? "From the running game" :
        source==="pending" ? "Reading equipment…" :
        source==="unavailable" ? "Equipment data is unavailable." :
        source==="save" ? "From save"+(time ? " · "+time : "") :
        source ? "Last observed"+(time ? " · "+time : "") : "";
      if(label.textContent!==text)label.textContent=text;
    }
  }

  showMode(mode) {
    this.mode=mode;
    dismissNativeTooltip(this.block);
    for(const [name,button] of [["equipped",this.gearButton],["backpack",this.bagButton]]) {
      const active=name===mode;
      button.setAttribute("aria-pressed",String(active));
      this.panes[name].section.dataset.active=String(active);
    }
    this.scheduleBagViewport();
  }

  updateEquipment(equipment) {
    const known=Array.isArray(equipment);
    const gear=array(equipment).filter(Boolean);
    this.gearButton.textContent=known ? "Equipment · "+gear.length : "Equipment";
    const {count,list}=this.panes.equipped;
    count.textContent=known ? String(gear.length) : "";
    const previous=this.focusedItem(list);
    list.hidden=!known;
    if(known)this.renderLoadout(gear);
    else list.replaceChildren();
    refreshNativeTooltips(list);
    this.restoreTabStop("equipped",previous);
    if(previous && !this.dialog.open)this.restoreItemFocus("equipped",previous);
  }

  focusedItem(list) {
    return list.contains(document.activeElement) ?
      document.activeElement?.closest(".item-button")?.dataset.item : null;
  }

  makeBagMenu(kind,label,heading) {
    const details=el("details","bag-menu bag-"+kind);
    const toggle=el("summary","bag-menu-toggle");
    const icon=el("span","bag-control-icon");icon.setAttribute("aria-hidden","true");
    const text=el("span","bag-control-label",label);
    toggle.append(icon,text);
    const popup=el("div","bag-menu-popup");
    const title=el("strong","bag-menu-heading",heading);
    const options=el("div","bag-menu-options");
    popup.append(title,options);details.append(toggle,popup);
    details.addEventListener("keydown",event=>{
      if(event.key!=="Escape" || !details.open)return;
      event.preventDefault();event.stopPropagation();details.open=false;
      toggle.focus({preventScroll:true});
    });
    return {details,toggle,text,label,options};
  }

  updateBagMenu(menu,choices,selected,change) {
    const keys=choices.map(([key])=>key).join("|");
    if(menu.keys===keys && menu.selected===selected)return;
    if(menu.keys!==keys){
      menu.keys=keys;
      menu.options.replaceChildren(...choices.map(([key,label])=>{
        const option=el("button","",label);option.type="button";option.dataset.choice=key;
        return option;
      }));
    }
    menu.selected=selected;
    for(const option of menu.options.children){
      const current=option.dataset.choice===selected;
      option.setAttribute("aria-pressed",String(current));
      option.onclick=()=>{
        menu.details.open=false;menu.toggle.focus({preventScroll:true});
        if(!current)change(option.dataset.choice);
      };
    }
    menu.details.hidden=choices.length<2;
    if(menu.details.hidden)menu.details.open=false;
    const label=choices.find(([key])=>key===selected)?.[1];
    menu.text.textContent=selected && label ? label : menu.label;
    menu.toggle.dataset.selected=String(Boolean(selected));
    menu.toggle.setAttribute("aria-label",menu.label+(selected && label ? " · "+label : ""));
  }

  updateBackpack(reset=false) {
    if(!this.focus)return;
    const full=this.data?.member || {};
    const known=Array.isArray(full.inventory) || full.inventoryAvailable===true;
    if(this.bagData?.inventory!==full.inventory || this.bagData?.art!==artVersion){
      const bag=array(full.inventory).filter(Boolean);
      const locations=new Map(bag.filter(item=>item.id).map(item=>[item.id,item]));
      const parents=new Set(bag.map(item=>item.containerId).filter(Boolean));
      const rows=bagRows(bag,locations,parents);
      const topLevel=rows.filter(row=>!locations.has(row.item.containerId));
      this.bagData={inventory:full.inventory,art:artVersion,locations,rows,topLevel};
    }
    const {locations,rows,topLevel}=this.bagData;
    if(this.container && !locations.has(this.container)){this.container=null;reset=true;}
    reset ||= this.bagReset;
    this.bagReset=false;
    const list=this.panes.backpack.list;
    this.bagAnchor=reset ? null : this.captureBagAnchor() || this.bagAnchor || this.lastBagAnchor;
    this.bagNeedsLayout=true;
    if(reset){
      this.cursor.backpack="";
      this.lastBagAnchor=null;
      dismissNativeTooltip(list);
    }
    const query=this.search.value.trim().toLocaleLowerCase();
    const category=this.bagCategory,sort=this.bagSort;
    if(!this.bagData.context || this.bagData.context.container!==this.container){
      const direct=this.container ? rows.filter(row=>row.item.containerId===this.container) : topLevel;
      const scope=this.container ? rows.filter(row=>row.path.some(parent=>parent.id===this.container)) : rows;
      const directRows=new Set(direct);
      const categories=new Set();
      for(const row of scope)for(const category of row.categories)categories.add(category);
      const sortValue=(row,key)=>key==="pickupOrder" && !directRows.has(row) ? undefined : row.item[key];
      const sorts=new Set(bagSorts.filter(([key])=>key && scope.some(row=>number(sortValue(row,key)))).map(([key])=>key));
      this.bagData.context={container:this.container,direct,scope,directRows,categories,sorts,sortValue,orders:new Map()};
    }
    const {direct,scope,directRows,categories,sorts,sortValue,orders}=this.bagData.context;
    const filtering=Boolean(query || category);
    const candidates=filtering ? scope : direct;
    const orderKey=(filtering ? "scope:" : "direct:")+sort;
    if(sort && !orders.has(orderKey))orders.set(orderKey,[...candidates].sort((a,b)=>{
      const left=sortValue(a,sort),right=sortValue(b,sort);
      if(!number(left))return number(right) ? 1 : 0;
      if(!number(right))return -1;
      return sort==="typeOrder" ? left-right : right-left;
    }));
    const ordered=sort ? orders.get(orderKey) : candidates;
    const items=filtering ? ordered.filter(row=>(!query || row.name.includes(query)) && (!category || row.categories.has(category))) : ordered;
    this.bagRows=items;
    this.bagRanks=new Map(items.map((row,index)=>[row.key,index]));
    const partial=full.inventoryTruncated ? "+" : "";
    this.bagButton.textContent="Backpack"+(known ? " · "+topLevel.length+partial : "");
    this.panes.backpack.count.textContent=known ? String(direct.length)+partial : "";
    this.bagControls.hidden=!known;
    this.clearBag.hidden=!(this.search.value || category);
    const availableCategories=bagCategories.filter(([key])=>key===category || categories.has(key));
    this.updateBagMenu(this.categoryMenu,[["","Showing All"],...availableCategories],category,key=>{
      this.bagCategory=key;this.updateBackpack(true);
    });
    const availableSorts=bagSorts.filter(([key])=>!key || key===sort || sorts.has(key));
    this.updateBagMenu(this.sortMenu,availableSorts,sort,key=>{
      this.bagSort=key;this.updateBackpack(true);
    });
    this.renderLocation(known,locations);
    list.hidden=!items.length;
    if(items.length)this.syncBagViewport();
    else {
      if(this.bagMounted.size){
        this.bagWindow.replaceChildren(this.bagGauge);
        this.bagMounted.clear();
      }
      this.bagWindowInput=null;
      this.bagTabStop=null;
      refreshNativeTooltips(list);
      if(this.bagAnchor?.focus && !this.dialog.open)(known ? this.search : this.panes.backpack.heading).focus({preventScroll:true});
    }
    let summary;
    if(!known)summary=this.readingBackpack() ? "Reading backpack…" : "Backpack data is unavailable.";
    else if(!items.length)summary=filtering ? "No matching items." :
      full.inventoryTruncated ? "No item stacks captured here." :
      this.container ? "This container is empty." : "The backpack is empty.";
    else {
      const noun=candidates.length===1 ? " item stack" : " item stacks";
      summary=filtering ? items.length+" of "+candidates.length+noun : items.length+noun;
      const nested=filtering ? items.filter(row=>!directRows.has(row)).length : scope.length-direct.length;
      if(nested>0)summary+=" · "+nested+(filtering ? " in containers" : " more in containers");
    }
    if(full.inventoryTruncated)summary+=" · Inventory capture is incomplete.";
    if(this.summary.textContent!==summary)this.summary.textContent=summary;
  }

  captureBagAnchor() {
    const list=this.panes.backpack.list,layout=this.bagLayout;
    if(this.bagNeedsLayout || !layout || !list.clientWidth || !this.bagRows.length)return null;
    const row=Math.floor(list.scrollTop/layout.pitch);
    const index=row*layout.columns;
    const focus=this.focusedItem(list);
    const focusIndex=this.bagRanks.get(focus);
    const focusTop=Math.floor(focusIndex/layout.columns)*layout.pitch;
    return {key:this.bagRows[index]?.key,index,offset:(list.scrollTop-row*layout.pitch)/layout.pitch,focus,
      focusVisible:focusTop+layout.cell>list.scrollTop && focusTop<list.scrollTop+list.clientHeight};
  }

  scheduleBagViewport() {
    if(this.bagFrame)return;
    this.bagFrame=requestAnimationFrame(()=>{
      this.bagFrame=0;this.syncBagViewport();
    });
  }

  syncBagViewport() {
    const list=this.panes.backpack.list;
    const width=this.bagWindow.clientWidth;
    if(!width || !this.bagRows.length)return;
    const {width:minCell,height:gap}=this.bagGauge.getBoundingClientRect();
    const columns=Math.max(1,Math.floor((width+gap)/(minCell+gap)));
    const cell=(width-gap*(columns-1))/columns,pitch=cell+gap;
    let focus;
    if(this.bagNeedsLayout || width!==this.bagLayout?.width || pitch!==this.bagLayout?.pitch){
      const anchor=this.bagAnchor || this.captureBagAnchor();
      this.bagAnchor=null;this.bagNeedsLayout=false;
      this.bagLayout={width,columns,cell,pitch};
      this.bagWindow.style.setProperty("--bag-cell",cell+"px");
      this.bagWindow.style.height=(Math.ceil(this.bagRows.length/columns)*pitch-gap)+"px";
      const index=anchor ? Math.min(this.bagRanks.get(anchor.key) ?? anchor.index,this.bagRows.length-1) : 0;
      list.scrollTop=(Math.floor(index/columns)+(anchor?.offset || 0))*pitch;
      focus=anchor?.focus;
      if(anchor?.focusVisible && this.bagRanks.has(focus))this.revealBagIndex(this.bagRanks.get(focus));
    }
    this.renderBagWindow(focus);
    const anchor=this.captureBagAnchor();
    if(anchor)this.lastBagAnchor={key:anchor.key,index:anchor.index,offset:anchor.offset};
  }

  revealBagIndex(index) {
    const layout=this.bagLayout;
    if(!layout)return;
    const list=this.panes.backpack.list;
    const top=Math.floor(index/layout.columns)*layout.pitch;
    if(top<list.scrollTop)list.scrollTop=top;
    else if(top+layout.cell>list.scrollTop+list.clientHeight)list.scrollTop=top+layout.cell-list.clientHeight;
  }

  renderBagWindow(restore) {
    const list=this.panes.backpack.list;
    const {columns,pitch}=this.bagLayout;
    const visible=Math.floor(list.scrollTop/pitch)*columns;
    const from=Math.max(0,visible-2*columns);
    const to=Math.min(this.bagRows.length,Math.ceil((list.scrollTop+list.clientHeight)/pitch+2)*columns);
    const active=restore || this.focusedItem(list);
    const ranks=[active,this.dialogItem?.mode==="backpack" ? this.dialogItem.key : null]
      .map(key=>this.bagRanks.get(key)).filter(index=>number(index) && (index<from || index>=to));
    const inputs=[this.bagRows,this.bagLayout,artVersion,from,to,...ranks];
    if(!equalInputs(this.bagWindowInput,inputs)){
      this.bagWindowInput=inputs;
      const indices=Array.from({length:to-from},(_,i)=>from+i);
      indices.push(...new Set(ranks));
      indices.sort((a,b)=>a-b);
      this.mountBagWindow(indices,columns,pitch);
    }
    const lastVisible=Math.ceil((list.scrollTop+list.clientHeight)/pitch)*columns;
    const cursor=this.bagRanks.get(this.cursor.backpack);
    const tabKey=this.bagMounted.has(active) ? active : cursor>=visible && cursor<lastVisible ? this.cursor.backpack :
      this.bagRows[visible]?.key;
    this.restoreTabStop("backpack",tabKey);
    refreshNativeTooltips(list);
    if(active && !this.dialog.open && this.focusedItem(list)!==active){
      (this.bagMounted.get(active)?.button || this.bagMounted.get(tabKey)?.button || this.search).focus({preventScroll:true});
    }
  }

  mountBagWindow(indices,columns,pitch) {
    const next=new Map();
    for(const index of indices){
      const {item,key,location,container}=this.bagRows[index];
      const previous=this.bagMounted.get(key);
      const button=previous?.item===item && previous.location===location && previous.container===container && previous.art===artVersion ? previous.button :
        this.itemButton(item,key,location,"backpack",container);
      if(button!==previous?.button || index!==previous?.index || this.bagLayout!==previous?.layout){
        button.style.insetInlineStart=(index%columns*pitch)+"px";
        button.style.insetBlockStart=(Math.floor(index/columns)*pitch)+"px";
      }
      next.set(key,{button,item,location,container,art:artVersion,index,layout:this.bagLayout});
    }
    for(const [key,{button}] of this.bagMounted)if(button!==next.get(key)?.button)button.remove();
    let position=this.bagGauge.nextSibling;
    for(const {button} of next.values()){
      if(button!==position)this.bagWindow.insertBefore(button,position);
      position=button.nextSibling;
    }
    this.bagMounted=next;
  }

  renderLocation(show,locations) {
    const path=show && this.container ? [{id:null,name:"Backpack"},...containerTrail(this.container,locations)] : [];
    const key=JSON.stringify(path.map(entry=>[entry.id,itemInfo(entry).name]));
    if(key===this.bagPath)return;
    this.bagPath=key;
    this.crumbs.hidden=!path.length;
    this.crumbs.replaceChildren();
    for(const entry of path){
      if(entry.id===this.container){
        const current=el("span","",itemInfo(entry).name);current.setAttribute("aria-current","location");
        this.crumbs.append(current);continue;
      }
      const button=el("button","",entry.id ? itemInfo(entry).name : entry.name);
      button.type="button";button.onclick=()=>this.openContainer(entry.id);
      this.crumbs.append(button);
    }
  }

  openContainer(id) {
    this.showMode("backpack");this.container=id;this.search.value="";this.bagCategory="";
    this.updateBackpack(true);
    const bag=this.panes.backpack;
    (bag.list.querySelector('.item-button[tabindex="0"]') || bag.heading).focus({preventScroll:true});
  }

  renderLoadout(gear) {
    const assigned=new Map();
    const extra=[];
    for(const item of gear){
      const slot=canonicalSlot(item.slot);
      if(Object.hasOwn(slotNames,slot) && !assigned.has(slot))assigned.set(slot,item);
      else extra.push(item);
    }
    const column=(slots,style)=>{
      const wrap=el("div",style);
      for(const [slot,key,label] of slots){
        const item=assigned.get(slot);
        const cell=el("div","equipment-cell");cell.dataset.slot=key;
        if(item)cell.append(this.itemButton(item,"slot:"+key,label,"equipped"));
        else {
          const entry=el("div","equipment-entry");
          const empty=el("span","empty-slot");
          empty.setAttribute("role","img");empty.setAttribute("aria-label",label+" · Empty");
          entry.append(empty,equipmentCopy(label));cell.append(entry);
        }
        wrap.append(cell);
      }
      return wrap;
    };
    const sides=el("div","equipment-layout");
    sides.append(column(armour,"equipment-armour"),column(accessories,"equipment-accessories"));
    const weapons=el("div","equipment-weapons");weapons.append(column(melee,"weapon-set"),column(ranged,"weapon-set"));
    const list=this.panes.equipped.list;
    list.replaceChildren(sides,weapons);
    if(extra.length){
      const rest=el("div","equipment-extras");
      rest.append(...extra.map((item,index)=>this.itemButton(item,"extra:"+viewableItem(item,index),
        slotNames[canonicalSlot(item.slot)] || human(item.slot) || "Equipped","equipped")));
      list.append(rest);
    }
  }

  itemButton(item,key,location,mode,container=false) {
    const info=itemInfo(item);
    const equipped=mode==="equipped";
    const button=el("button",equipped ? "item-button inventory-tile equipment-entry" : "item-button inventory-tile");
    button.type="button";button.dataset.item=key;button.tabIndex=-1;
    const qty=number(item.count) && item.count>1 ? " · Qty "+item.count : "";
    button.setAttribute("aria-label",info.name+" · "+location+qty);
    button.setAttribute("aria-haspopup","dialog");
    if(info.rarity)button.dataset.rarity=rarityKey(info.rarity);
    if(container)button.dataset.container="true";
    button.append(itemImage(info,item,"item-thumb"));
    if(equipped)button.append(equipmentCopy(location,info.name));
    button.addEventListener("focus",()=>{
      this.cursor[mode]=key;
      this.restoreTabStop(mode,key);
    });
    bindNativeTooltip(button,{title:info.name,description:info.description,icon:info.icon,itemEffects:info.effects,
      itemProperties:baseItemProperties(info),itemEnchantment:signedBonus(info.weaponEnchantment),
      detail:location,rarity:info.rarity,count:item.count},{inspect:false,key,scope:this.panes[mode].list,
      viewport:mode==="backpack" ? this.panes.backpack.list : undefined,
      available:()=>!this.dialog.open});
    button.onclick=()=>this.inspect(item,location,button,mode,container);
    return button;
  }

  restoreTabStop(mode,key) {
    if(mode==="backpack"){
      const selected=this.bagMounted.get(key || this.cursor.backpack)?.button || this.bagMounted.values().next().value?.button;
      if(this.bagTabStop!==selected){
        if(this.bagTabStop)this.bagTabStop.tabIndex=-1;
        if(selected)selected.tabIndex=0;
        this.bagTabStop=selected;
      }
      return;
    }
    const buttons=Array.from(this.panes[mode].list.querySelectorAll(".item-button"));
    const selected=buttons.find(b=>b.dataset.item===(key || this.cursor[mode])) || buttons[0];
    buttons.forEach(b=>{b.tabIndex=b===selected ? 0 : -1;});
  }

  restoreItemFocus(mode,key) {
    const pane=this.panes[mode];
    if(mode==="backpack" && this.bagRanks.has(key)){
      this.focusBagIndex(this.bagRanks.get(key));
      return;
    }
    const selected=Array.from(pane.list.querySelectorAll(".item-button")).find(b=>b.dataset.item===key);
    const fallback=pane.list.querySelector('.item-button[tabindex="0"]') || pane.heading;
    (selected || fallback).focus({preventScroll:true});
  }

  navigateItems(event,list) {
    const origin=event.target.closest(".item-button");
    if(!origin)return;
    const keys={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]};
    if(!keys[event.key] && event.key!=="Home" && event.key!=="End")return;
    if(list===this.panes.backpack.list && (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey))return;
    event.preventDefault();
    if(list===this.panes.backpack.list){
      if(!this.bagLayout)return;
      const index=this.bagRanks.get(origin.dataset.item);
      const last=this.bagRows.length-1,columns=this.bagLayout.columns;
      if(event.key==="Home"){this.focusBagIndex(0);return;}
      if(event.key==="End"){this.focusBagIndex(last);return;}
      const [dx,dy]=keys[event.key];
      const row=Math.floor(index/columns),column=index%columns;
      const nextRow=Math.max(0,Math.min(row+dy,Math.floor(last/columns)));
      const nextColumn=Math.max(0,Math.min(column+dx,columns-1));
      this.focusBagIndex(Math.min(last,nextRow*columns+nextColumn));
      return;
    }
    const items=Array.from(list.querySelectorAll(".item-button"));
    if(event.key==="Home"){items[0]?.focus();return;}
    if(event.key==="End"){items.at(-1)?.focus();return;}
    const [dx,dy]=keys[event.key];
    const center=button=>{
      const rect=button.getBoundingClientRect();
      return [rect.left+rect.width/2,rect.top+rect.height/2];
    };
    const [x,y]=center(origin);
    let selected=null,best=Infinity;
    for(const button of items){
      if(button===origin)continue;
      const [u,v]=center(button);
      const ahead=dx*(u-x)+dy*(v-y);
      if(ahead<3)continue;
      const across=Math.abs(dy*(u-x)-dx*(v-y));
      const score=ahead+across*3;
      if(score<best){best=score;selected=button;}
    }
    selected?.focus();
  }

  focusBagIndex(index) {
    if(!this.bagLayout || !this.bagRows[index] || !this.panes.backpack.list.clientWidth)return;
    this.revealBagIndex(index);
    this.renderBagWindow();
    this.bagMounted.get(this.bagRows[index].key)?.button.focus({preventScroll:true});
  }

  inspect(item,location,button,mode,container) {
    dismissNativeTooltip();
    const info=itemInfo(item);
    const card=el("div","inspect-card");
    card.dataset.rarity=rarityKey(info.rarity);
    const head=el("div","inspect-heading");
    const close=el("button","inspect-close","Close");close.type="button";close.onclick=()=>this.dialog.close();
    const artBox=el("div","inspect-art");
    const image=artImage(info.icon,"inspect-icon");if(image)artBox.append(image);
    const title=el("h2","",info.name);title.id="item-title";
    const subtitle=el("div","inspect-copy");
    subtitle.append(title,el("p","inspect-slot",location));
    if(info.rarity)subtitle.append(el("span","item-rarity",info.rarity));
    if(image)head.append(artBox);
    const content=el("div","inspect-content bg3-scrollport");
    head.append(subtitle,close);card.append(head,content);
    const base=renderItemProperties(baseItemProperties(info),"inspect-properties item-base-properties");
    if(base)content.append(base);
    const effects=info.effects.length ? renderItemEffects(info.effects,signedBonus(info.weaponEnchantment)) : null;
    if(effects)content.append(effects);
    let unitWeight=info.weight;
    if(number(item.weight)){
      unitWeight=item.count>1 && !item.isContainer && item.weight>0 ? item.weight/item.count : null;
    }
    const details=renderItemProperties([
      ["Stack size",item.count],["Value",number(item.value)?item.value.toLocaleString()+" gp":null],
      ["Weight",number(item.weight)?item.weight.toLocaleString(undefined,{maximumFractionDigits:3})+" kg":null],
      ["Unit weight",number(unitWeight)?unitWeight.toLocaleString(undefined,{maximumFractionDigits:3})+" kg":null]],"inspect-properties");
    if(details)content.append(details);
    const desc=normalizeParagraph(info.description);
    if(desc)content.append(el("p",effects || base ? "inspect-description item-lore" : "inspect-description",desc));
    if(container && item.id){
      const open=el("button","open-container","Open container");open.type="button";
      open.onclick=()=>{
        this.dialogItem=null;
        this.dialog.close();
        this.openContainer(item.id);
      };
      content.append(open);
    }
    if(item.statsId || item.templateId || item.id){
      const tech=el("details","native-ids");tech.append(el("summary","","Game identifiers"));
      const ids=el("dl","");
      for(const [k,v] of [["Stats",item.statsId],["Template",item.templateId],["Item",item.id]])if(v)ids.append(el("dt","",k),el("dd","",v));
      tech.append(ids);content.append(tech);
    }
    this.dialogItem={mode,key:button.dataset.item};
    this.dialog.replaceChildren(card);
    if(!this.dialog.open)this.dialog.showModal();
    if(content.scrollHeight>content.clientHeight)content.tabIndex=0;
    close.focus({preventScroll:true});
  }

  renderEffects(member,reading) {
    const groups=[];
    const entries=array(member.statuses).filter(r=>r && typeof r.name==="string" && r.name);
    if(entries.length){
      const partial=member.statusesTruncated;
      const block=el("section","sheet-disclosure condition-list");
      const head=el("div","conditions-head");
      const heading=el("h2","","Conditions");
      heading.append(" ",el("small","pane-count",entries.length+(partial?"+":"")));
      heading.tabIndex=-1;head.append(heading);block.append(head);
      if(this.observedSource(this.data?.detailsSource,true)==="sampled"){
        const stamp=detailDate(this.data.detailsAt);
        head.append(el("p","detail-source","Last observed"+(stamp?" · "+stamp:"")));
      }
      const list=el("ul","effects-list");
      const keyUses=new Map();
      for(const row of entries){
        const li=el("li","");
        const native=nativeDescription("statuses",row.id);
        const trigger=native ? el("button","effect-content effect-trigger native-description-trigger") : el("span","effect-content");
        const icon=assetURL(art.icons?.[row.icon]);
        const img=artImage(icon,"effect-art");
        if(img){img.loading="lazy";trigger.append(img);}
        trigger.append(el("span","effect-name",row.name));
        if(native){
          trigger.type="button";
          const nth=(keyUses.get(row.id) || 0)+1;
          keyUses.set(row.id,nth);
          bindNativeTooltip(trigger,{...native,title:native.title || row.name,icon:native.icon || icon},{
            key:[this.focus.id,"condition",row.id,nth].join(":"),scope:this.effects,
            fallbackFocus:()=>this.effects.querySelector("h2") || this.stats.querySelector("button") || this.panes.equipped.heading
          });
        }
        li.append(trigger);
        list.append(li);
      }
      block.append(list);
      if(partial)block.append(el("p","item-count","Showing the available entries."));
      groups.push(block);
    }else if(reading){
      const message=el("p","condition-list item-count","Reading conditions…");
      message.setAttribute("role","status");
      groups.push(message);
    }
    this.effects.replaceChildren(...groups);
    refreshNativeTooltips(this.effects);
  }
}
