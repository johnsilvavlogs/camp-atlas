import assert from "node:assert/strict";
import test from "node:test";
import {PartyEdges} from "./web/party-edges.js";
import {chooseLayer} from "./web/map.js";

function setup() {
  let writes=0;
  const document={createElement:()=>new Element(),activeElement:null};
  class Element extends EventTarget {
    constructor() {
      super();
      this.ownerDocument=document;
      this.children=[];this.dataset={};this.attributes=new Map();
      this.style=new Proxy({}, {set(target,key,value){target[key]=value;writes++;return true;}});
    }
    append(...children) { this.children.push(...children); }
    insertBefore(child, reference) { this.children.splice(this.children.indexOf(reference),0,child); }
    replaceChildren(...children) { this.children=children; }
    get firstElementChild() { return this.children[0]; }
    contains(node) { return this===node || this.children.some(child=>child.contains(node)); }
    focus() { document.activeElement=this; }
    setAttribute(key,value) { this.attributes.set(key,value);writes++; }
    hasAttribute(key) { return this.attributes.has(key); }
    removeAttribute(key) { this.attributes.delete(key); }
  }

  const stage=new Element(), canvas=new Element();
  canvas.id="map";stage.append(canvas);
  stage.querySelector=()=>canvas;
  const selections=[];
  const view=new PartyEdges(stage,id=>selections.push(id),member=>member.portrait);
  const bounds={minX:-200,maxX:200,minZ:-200,maxZ:200};
  const floor={id:"floor",bounds,maxY:10};
  const upper={id:"upper",bounds,minY:10};
  const focus={id:"player",x:0,z:0,y:0,region:"test"};
  const map={
    region:"test", w:390, h:400, active:floor, layers:[floor,upper], focus,
    pane:{drawn:true,pins:new Map(),obstructions:[],focusRects:[]}, party:[focus],
    get focusFloor(){return chooseLayer(this.layers,this.focus);},
    get memberFloors(){return new Map(this.party.filter(member=>!member.region || member.region===this.region)
      .map(member=>[member.id,chooseLayer(this.layers,member)]));},
    screen(position){return {x:this.w/2+5*position.x,y:this.h/2-5*position.z};},
    visibleMembers(){return this.party;},
  };
  const button=edge=>view.layer.children.find(node=>node.dataset.edge===edge);
  return {view,map,canvas,document,button,selections,writes:()=>writes};
}

test("only off-screen companions on a known matching physical floor can be indicated",()=>{
  const {view,map,button,selections}=setup();
  map.party.push(
    {id:"east",name:"Shadowheart",x:100,y:0,z:0,portrait:"/portrait.png"},
    {id:"higher",name:"Higher floor",x:-100,y:15,z:0},
    {id:"region",name:"Different region",x:0,y:0,z:100,region:"elsewhere"},
    {id:"unknown",name:"Unverified floor",x:0,z:-100},
    {id:"visible",name:"Already visible",x:0,y:0,z:6},
  );
  view.update(map);
  assert.equal(button("east").title,"Shadowheart · east");
  assert.equal(button("east").children[0].children[1].src,"/portrait.png");
  assert.equal(button("west"),undefined);
  assert.equal(button("north"),undefined);
  assert.equal(button("south"),undefined);
  button("east").onclick();
  assert.deepEqual(selections,["east"]);

  map.pane.drawn=false;view.update(map);
  assert.equal(view.layer.hidden,true);
  map.pane.drawn=true;map.focus={...map.focus,y:NaN};view.update(map);
  assert.equal(view.layer.hidden,true);
});

test("a crowded edge keeps one stable control and lets the keyboard reach each member",()=>{
  const {view,map,button,selections,document,canvas,writes}=setup();
  map.party.push(
    {id:"shadowheart",name:"Shadowheart",x:100,y:0,z:0},
    {id:"astarion",name:"Astarion",x:110,y:0,z:0},
    {id:"auntie",name:"Auntie Ethel",x:120,y:0,z:0},
  );
  view.update(map);
  const east=button("east");
  const firstWrites=writes();
  view.update(map);
  assert.equal(writes(),firstWrites);
  assert.equal(button("east"),east);
  assert.equal(east.children[0].children[0].textContent,"S");
  assert.equal(east.children[1].textContent,"+2");

  east.onclick();
  assert.equal(view.chooser.hidden,false);
  assert.equal(document.activeElement.dataset.id,"shadowheart");
  const rows=view.choices.children;
  assert.deepEqual(rows.map(row=>row.dataset.id),["shadowheart","astarion","auntie"]);
  rows[1].onclick();
  assert.deepEqual(selections,["astarion"]);
  assert.equal(view.chooser.hidden,true);
  assert.equal(document.activeElement,canvas);
});

test("placement reserves the zoom controls and leaves nearby map pins tappable",()=>{
  const {view,map,button}=setup();
  map.party.push({id:"east",name:"Astarion",x:100,y:0,z:20});
  map.pane.obstructions=[{x:328,y:0,w:62,h:147}];
  map.pane.pins.set("pin",{pin:{anchor:{x:33,z:0}},labelBox:{x:-66,y:24,w:66,h:22}});
  view.update(map);
  const east=button("east");
  const top=Number.parseFloat(east.style.top)-22;
  assert.ok(top>147,"button should stay below the three touch-sized zoom controls");
  assert.ok(top>246,"button should clear the pin and its label below");
});

test("directions clear a floating party rail and drawer while staying selectable after a resize",()=>{
  const {view,map,button,selections}=setup();
  map.party.push({id:"west",name:"Shadowheart",x:-100,y:0,z:0});
  map.pane.obstructions=[{x:0,y:0,w:54,h:400},{x:54,y:0,w:178,h:155}];
  view.update(map);
  const west=button("west");
  assert.ok(parseFloat(west.style.left)-22>=54,"a full-height rail moves the button inward");
  assert.ok(parseFloat(west.style.top)-22>=155,"its action stays open below the drawer");

  map.w=270;map.h=202;
  map.pane.obstructions=[{x:0,y:0,w:142,h:50},{x:0,y:166,w:270,h:36}];
  map.pane.focusRects=[{x:0,y:70,w:60,h:23}];
  view.update(map);
  assert.equal(button("west"),west);
  assert.equal(parseFloat(west.style.left),30);
  const top=parseFloat(west.style.top)-22;
  assert.ok(top>=93 && top+44<=166,"resized directions clear the focus nameplate and the bottom controls");
  west.onclick();
  assert.deepEqual(selections,["west"]);
});
