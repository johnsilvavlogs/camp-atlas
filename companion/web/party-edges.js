const edges = ["north", "east", "south", "west"];
const compass = ["east", "southeast", "south", "southwest", "west", "northwest", "north", "northeast"];
const buttonRadius = 22;
const finite = Number.isFinite;
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const box = (x,y,radius) => ({x:x-radius,y:y-radius,w:2*radius,h:2*radius});
const overlaps = (a,b) => a.x<b.x+b.w && b.x<a.x+a.w && a.y<b.y+b.h && b.y<a.y+a.h;

function bearing(point, w, h) {
  const x=point.x-w/2, y=point.y-h/2;
  const horizontal=w/2/Math.abs(x), vertical=h/2/Math.abs(y);
  const degrees=Math.atan2(y,x)*180/Math.PI;
  const direction=compass[(Math.round(degrees/45)+8)%8];
  if(horizontal<vertical) return {edge:x>0 ? "east" : "west", along:h/2+y*horizontal, degrees, direction};
  return {edge:y>0 ? "south" : "north", along:w/2+x*vertical, degrees, direction};
}

function edgeSlot(edge, desired, w, h, obstacles) {
  const horizontal=edge==="north" || edge==="south";
  const start=buttonRadius+8, end=Math.floor(horizontal ? w : h)-start;
  const innerEnd=Math.floor(horizontal ? h : w)-start;
  if(end<start || innerEnd<start)return null;
  const outward=edge==="north" || edge==="west";
  const clearance=buttonRadius+4;
  const fixedStart=outward ? start : innerEnd;
  const lanes=new Set([fixedStart]);
  // Only move inward if the requested edge has no open slot.
  for(const obstacle of obstacles){
    const from=horizontal ? obstacle.y : obstacle.x;
    const size=horizontal ? obstacle.h : obstacle.w;
    const next=outward ? Math.ceil(from+size+clearance) : Math.floor(from-clearance);
    if(next>=start && next<=innerEnd)lanes.add(next);
  }
  for(const fixed of [...lanes].sort((a,b)=>Math.abs(a-fixedStart)-Math.abs(b-fixedStart))){
    const candidates=[Math.round(clamp(desired,start,end)),start,end];
    const blockers=obstacles.filter(obstacle=>{
      const from=horizontal ? obstacle.y : obstacle.x;
      const size=horizontal ? obstacle.h : obstacle.w;
      return from<fixed+clearance && from+size>fixed-clearance;
    });
    for(const obstacle of blockers){
      const from=horizontal ? obstacle.x : obstacle.y;
      const size=horizontal ? obstacle.w : obstacle.h;
      candidates.push(Math.floor(from-clearance),Math.ceil(from+size+clearance));
    }
    for(const along of candidates.sort((a,b)=>Math.abs(a-desired)-Math.abs(b-desired))){
      if(along<start || along>end)continue;
      const x=horizontal ? along : fixed, y=horizontal ? fixed : along;
      const target=box(x,y,buttonRadius+2);
      if(!blockers.some(obstacle=>overlaps(target,obstacle)))return {x,y};
    }
  }
  return null;
}

function pinObstacles(map) {
  const obstacles=[];
  for(const {pin,labelBox} of map.pane.pins.values()){
    const {x,y}=map.screen(pin.anchor);
    if(x>=-24 && y>=-24 && x<=map.w+24 && y<=map.h+24)obstacles.push(box(x,y,24));
    if(labelBox)obstacles.push({...labelBox,x:x+labelBox.x,y:y+labelBox.y});
  }
  return obstacles;
}

function element(document, tag, className) {
  const node=document.createElement(tag);
  node.className=className;
  return node;
}

function avatar(document) {
  const node=element(document,"span","party-edge-avatar");
  node.setAttribute("aria-hidden","true");
  const initials=document.createElement("span"), image=document.createElement("img");
  image.alt="";image.decoding="async";image.hidden=true;
  image.onload=()=>{image.hidden=false;};
  image.onerror=()=>{image.hidden=true;};
  node.append(initials,image);
  return {node,initials,image,url:null};
}

function setAvatar(view, {name,portrait}) {
  const initials=name.split(/\s+/u).slice(0,2).map(word=>Array.from(word)[0]).join("").toLocaleUpperCase();
  if(view.initials.textContent!==initials)view.initials.textContent=initials;
  if(view.url===portrait)return;
  view.url=portrait;view.image.hidden=true;
  if(portrait)view.image.src=portrait;
  else view.image.removeAttribute("src");
}

export class PartyEdges {
  constructor(stage, onSelect, portraitFor) {
    this.stage=stage;
    this.document=stage.ownerDocument;
    this.onSelect=onSelect;
    this.portraitFor=portraitFor;
    this.layer=element(this.document,"div","party-edge-layer");
    this.layer.hidden=true;
    this.buttons=new Map();

    const document=this.document;
    this.chooser=element(document,"section","party-edge-chooser");
    this.chooser.id="party-edge-chooser";
    this.chooser.hidden=true;
    this.chooser.setAttribute("aria-label","Off-screen party members");
    const header=element(document,"header","party-edge-chooser-header");
    this.heading=document.createElement("strong");
    const close=element(document,"button","party-edge-close");
    close.type="button";close.textContent="×";close.setAttribute("aria-label","Close party member chooser");
    close.onclick=()=>this.closeChooser(true);
    header.append(this.heading,close);
    this.choices=element(document,"div","party-edge-choices");
    this.chooser.append(header,this.choices);
    this.layer.append(this.chooser);
    this.layer.addEventListener("keydown",event=>{
      if(event.key!=="Escape" || !this.openEdge)return;
      event.preventDefault();event.stopPropagation();this.closeChooser(true);
    });
    stage.addEventListener("pointerdown",event=>{
      if(this.openEdge && !this.layer.contains(event.target))this.closeChooser();
    });
    stage.append(this.layer);
  }

  clear() {
    if(this.layer.hidden)return;
    if(this.layer.contains(this.document.activeElement))this.focusMap();
    this.closeChooser();
    this.layer.hidden=true;
    this.key=null;
  }

  update(map) {
    const {active, focus, focusFloor, memberFloors, region, w, h}=map;
    if(!active || !focus || !region || !w || !h || map.suspended || !map.pane.drawn){
      this.clear();return;
    }
    const heightRequired=finite(active.minY) || finite(active.maxY);
    if(focusFloor?.id!==active.id || (heightRequired && !finite(focus.y))){this.clear();return;}

    const pane=map.pane;
    const groups=new Map(), obstacles=[...pane.obstructions,...pane.focusRects];
    for(const member of map.visibleMembers()){
      const point=map.screen(member);
      if(!finite(point.x) || !finite(point.y))continue;
      const {x,y}=point;
      if(x>=-6 && x<=w+6 && y>=-6 && y<=h+6){
        if(member.id!==focus.id)obstacles.push(box(x,y,16));
        continue;
      }
      if(!member.id || member.id===focus.id || memberFloors.get(member.id)?.id!==active.id ||
         (heightRequired && !finite(member.y)))continue;
      const aim=bearing(point,w,h);
      const name=String(member.name || "").trim() || "Party member";
      if(!groups.has(aim.edge))groups.set(aim.edge,[]);
      groups.get(aim.edge).push({id:member.id,name,portrait:this.portraitFor(member) || null,...aim});
    }
    if(!groups.size){this.clear();return;}
    obstacles.push(...pinObstacles(map));
    const layout=[];
    for(const edge of edges){
      const members=groups.get(edge);
      if(!members)continue;
      const desired=members.reduce((sum,member)=>sum+member.along,0)/members.length;
      const slot=edgeSlot(edge,desired,w,h,obstacles);
      if(!slot)continue;
      obstacles.push(box(slot.x,slot.y,buttonRadius+4));
      layout.push({edge,...slot,members});
    }
    if(!layout.length){this.clear();return;}
    const key=JSON.stringify(layout.map(({edge,x,y,members})=>[edge,x,y,members.map(member=>
      [member.id,member.name,member.portrait,member.direction,Math.round(member.degrees)])]));
    if(key===this.key)return;
    this.key=key;
    this.layer.hidden=false;
    const shown=new Set();
    for(const item of layout){
      shown.add(item.edge);
      this.updateButton(item);
    }
    for(const [edge, entry] of this.buttons){
      if(shown.has(edge))continue;
      if(entry.button===this.document.activeElement)this.focusMap();
      entry.button.hidden=true;entry.members=[];
    }
    if(this.openEdge){
      const entry=this.buttons.get(this.openEdge);
      if(entry.members.length<2){
        this.closeChooser();
        if(entry.button.hidden)this.focusMap();else entry.button.focus({preventScroll:true});
      }else this.renderChooser(this.openEdge);
    }
  }

  createButton(edge) {
    const button=element(this.document,"button","party-edge-button");
    button.type="button";button.dataset.edge=edge;
    const art=avatar(this.document), count=element(this.document,"span","party-edge-count");
    const arrow=element(this.document,"span","party-edge-chevron");
    count.setAttribute("aria-hidden","true");arrow.setAttribute("aria-hidden","true");
    button.append(art.node,count,arrow);
    const entry={button,art,count,arrow,members:[]};
    button.onclick=()=>{
      const [first,...others]=entry.members;
      if(!first)return;
      if(!others.length){this.select(first.id);return;}
      if(this.openEdge===edge){this.closeChooser(true);return;}
      this.closeChooser();
      this.openEdge=edge;this.chooser.hidden=false;
      button.setAttribute("aria-expanded","true");
      this.renderChooser(edge);
      this.choices.firstElementChild?.focus({preventScroll:true});
    };
    this.buttons.set(edge,entry);
    this.layer.insertBefore(button,this.chooser);
    return entry;
  }

  updateButton({edge,x,y,members}) {
    const entry=this.buttons.get(edge) || this.createButton(edge);
    const [first]=members, grouped=members.length>1;
    entry.members=members;
    const {button,count,arrow}=entry;
    button.hidden=false;
    button.style.left=x+"px";button.style.top=y+"px";
    const degrees=grouped ? [-90,0,90,180][edges.indexOf(edge)] : Math.round(first.degrees);
    arrow.style.transform=`rotate(${degrees+45}deg) translate(15px, -15px)`;
    setAvatar(entry.art,first);
    count.hidden=!grouped;
    count.textContent=grouped ? `+${members.length-1}` : "";
    const name=grouped ? `${members.length} party members to the ${edge}` : `${first.name} · ${first.direction}`;
    button.title=name;
    button.setAttribute("aria-label",grouped ? `Show ${name}` : `Center map on ${first.name}, ${first.direction}`);
    if(grouped){
      button.setAttribute("aria-controls",this.chooser.id);
      button.setAttribute("aria-expanded",String(this.openEdge===edge));
    }else{
      button.removeAttribute("aria-controls");button.removeAttribute("aria-expanded");
    }
  }

  renderChooser(edge) {
    const {members}=this.buttons.get(edge);
    const key=JSON.stringify([edge,members.map(({id,name,portrait})=>[id,name,portrait])]);
    if(key===this.chooserKey)return;
    this.chooserKey=key;
    this.heading.textContent=`Party to the ${edge}`;
    const focusedId=this.document.activeElement?.dataset?.id;
    const keepFocus=this.choices.contains(this.document.activeElement);
    const rows=members.map(member=>{
      const button=element(this.document,"button","party-edge-choice");
      button.type="button";button.dataset.id=member.id;
      const art=avatar(this.document), name=this.document.createElement("span");
      setAvatar(art,member);name.textContent=member.name;
      button.append(art.node,name);
      button.onclick=()=>this.select(member.id);
      return button;
    });
    this.choices.replaceChildren(...rows);
    if(keepFocus)(rows.find(row=>row.dataset.id===focusedId) || rows[0])?.focus({preventScroll:true});
  }

  closeChooser(restoreFocus=false) {
    if(!this.openEdge)return;
    const {button}=this.buttons.get(this.openEdge);
    if(button.hasAttribute("aria-expanded"))button.setAttribute("aria-expanded","false");
    this.openEdge=null;
    this.chooser.hidden=true;
    if(restoreFocus && !button.hidden)button.focus({preventScroll:true});
  }

  focusMap() {
    this.stage.querySelector("#map")?.focus({preventScroll:true});
  }

  select(id) {
    this.closeChooser();
    this.onSelect(id);
    this.focusMap();
  }
}
