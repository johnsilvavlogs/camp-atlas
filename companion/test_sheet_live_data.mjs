import assert from "node:assert/strict";
import test from "node:test";
import {CharacterSheet,assetRevision,loadGameAssets,nativeDescription,portraitURL} from "./web/sheet.js";
import {renderRepertoire} from "./web/repertoire.js";

const json=(value,headers={})=>new Response(JSON.stringify(value),{headers});
const replaceGlobal=(t,key,value)=>{
  const original=Object.getOwnPropertyDescriptor(globalThis,key);
  globalThis[key]=value;
  t.after(()=>{if(original)Object.defineProperty(globalThis,key,original);else delete globalThis[key];});
};

class TestNode extends EventTarget {
  children=[];
  dataset={};
  attributes=new Map();
  tabIndex=-1;
  queries=0;

  constructor(tag){super();this.tag=tag;}
  get firstChild(){return this.children[0];}
  get nextSibling(){return this.parent?.children[this.parent.children.indexOf(this)+1];}
  get textContent(){return [this.label,...this.children.map(child=>child.textContent)].join("");}
  set textContent(value){this.label=String(value);}
  setAttribute(key,value){this.attributes.set(key,value);}
  append(...nodes){
    for(const node of nodes){
      if(node.tag==="fragment")this.append(...node.children);
      else this.insertBefore(node,null);
    }
  }
  insertBefore(node,next){
    node.remove();
    const index=next ? this.children.indexOf(next) : this.children.length;
    this.children.splice(index,0,node);node.parent=this;
  }
  remove(){
    if(!this.parent)return;
    const index=this.parent.children.indexOf(this);
    this.parent.children.splice(index,1);this.parent=null;
    if(document.activeElement===this)document.activeElement=document.body;
  }
  replaceChildren(...nodes){
    for(const child of [...this.children])child.remove();
    this.append(...nodes);
  }
  contains(node){return node===this || this.children.some(child=>child.contains(node));}
  closest(selector){return "."+this.className===selector ? this : this.parent?.closest(selector);}
  querySelectorAll(selector){
    this.queries++;
    return this.children.flatMap(child=>[
      ...("."+child.className===selector ? [child] : []),...child.querySelectorAll(selector)
    ]);
  }
  find(className){return this.className===className ? this : this.children.map(child=>child.find(className)).find(Boolean);}
  focus(){document.activeElement=this;}
}

function useTestDocument(t){
  const body=new TestNode("body");
  replaceGlobal(t,"document",{body,activeElement:body,createElement:tag=>new TestNode(tag),
    createDocumentFragment:()=>new TestNode("fragment")});
  replaceGlobal(t,"ResizeObserver",class {observe(){} unobserve(){}});
}

test("character polls retain newer clocks without redrawing unchanged sections",async t=>{
  replaceGlobal(t,"location",{href:"http://localhost:48743/",origin:"http://localhost:48743"});
  const initial={id:"actor",source:"live",updatedAt:"first",member:{inventory:[{id:"item",count:1}],spells:[{id:"spell"}]}};
  const incoming=[json(initial,{"X-Atlas-Revision":"r1"}),
    json({base:"r1",revision:"r2",ops:[["set",["updatedAt"],"second"]]},
      {"X-Atlas-Revision":"r2","X-Atlas-Delta":"1"}),
    new Response(null,{status:304,headers:{"X-Atlas-Revision":"r2"}}),
    json({base:"r2",revision:"r3",ops:[["set",["member","inventory",0,"count"],2]]},
      {"X-Atlas-Revision":"r3","X-Atlas-Delta":"1"})];
  const requests=[];
  replaceGlobal(t,"fetch",async(url,options)=>{requests.push({url,...options});return incoming.shift();});
  let paints=0;
  const sheet=Object.assign(Object.create(CharacterSheet.prototype),{
    focus:{id:"actor"},source:"live",campaign:"example",key:"active",paint(){paints++;}
  });
  const read=()=>sheet.read(sheet.key);
  await read();
  const member=sheet.data.member;
  await read();
  assert.equal(sheet.data.updatedAt,"second");
  assert.equal(sheet.data.member,member);
  assert.equal(requests[1].headers["X-Atlas-Base"],"r1");
  await read();
  assert.equal(paints,1);
  await read();
  assert.equal(paints,2);
  assert.equal(sheet.data.member.inventory[0].count,2);
  assert.equal(sheet.data.member.spells,member.spells);
  assert.equal(sheet.request,null);

  let entered,finish,replacedSignal;
  const requested=new Promise(resolve=>{entered=resolve;});
  const late=new Promise(resolve=>{finish=resolve;});
  globalThis.fetch=async(_url,{signal})=>{replacedSignal=signal;entered();return late;};
  const superseded=read();
  await requested;
  CharacterSheet.prototype.resetReader.call(sheet);
  assert.equal(sheet.reader,null);
  assert.equal(replacedSignal.aborted,true);
  finish(json(initial,{"X-Atlas-Revision":"late"}));
  await superseded;
  assert.equal(sheet.data.member.inventory[0].count,2);
});

test("paused sheets retain inventory and wait for a confirmed detail reply to restore live labels",async t=>{
  useTestDocument(t);
  replaceGlobal(t,"location",{href:"http://localhost:48743/",origin:"http://localhost:48743"});
  const stamp="2026-12-07T01:00:00Z",focus={id:"actor"},key='["example","session","actor","live"]';
  const initial={id:focus.id,source:"live",equipmentSource:"live",inventorySource:"live",updatedAt:stamp,
    member:{equipment:[{slot:"Helmet",name:"Hat"}],inventory:[{id:"item",count:1}]}};
  const received=[],equipped={source:{textContent:""}},backpack={source:{textContent:""}};
  let reply=()=>json(initial,{"X-Atlas-Revision":"r1"});
  replaceGlobal(t,"fetch",async(_url,options)=>{received.push(options);return reply();});
  const sheet=Object.assign(Object.create(CharacterSheet.prototype),{key,focus,source:"live",campaign:"example",
    session:"session",stamp,panes:{equipped,backpack},paint(){this.showSource();}});
  await sheet.read(key);
  assert.equal(equipped.source.textContent,"From the running game");
  assert.equal(backpack.source.textContent,"From the running game");
  const data=sheet.data,reader=sheet.reader;

  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  let finish;
  reply=()=>new Promise(resolve=>{finish=resolve;});
  sheet.nextRead=0;sheet.refresh();await tick();
  assert.equal(received.length,2);
  sheet.show(focus,"live",stamp,"session","example",true);
  assert.equal(received[1].signal.aborted,true);
  assert.equal(sheet.key,key);
  assert.equal(sheet.reader,reader);
  assert.equal(sheet.data,data);
  assert.match(equipped.source.textContent,/^Last observed/);
  assert.match(backpack.source.textContent,/^Last observed/);
  finish(json({...initial,member:{inventory:[]}}, {"X-Atlas-Revision":"late"}));
  await tick();
  sheet.refresh();await tick();
  assert.equal(received.length,2);
  assert.equal(sheet.data,data);

  document.hidden=true;
  sheet.show(focus,"live",stamp,"session","example");await tick();
  assert.equal(received.length,2);
  assert.match(equipped.source.textContent,/^Last observed/);
  document.hidden=false;
  reply=()=>new Response(null,{status:204,headers:{"X-Atlas-Revision":"r1"}});
  sheet.refresh();await tick();
  assert.equal(received.length,3);
  assert.equal(received[2].headers["X-Atlas-Base"],"r1");
  assert.equal(equipped.source.textContent,"From the running game");
  assert.equal(backpack.source.textContent,"From the running game");
  assert.equal(sheet.data,data);
});

test("the existing poll loop briefly advances visible warmup reads and uses the normal interval on ready or failed reads",async t=>{
  useTestDocument(t);
  replaceGlobal(t,"location",{href:"http://localhost:48743/",origin:"http://localhost:48743"});
  let now=0;
  replaceGlobal(t,"performance",{now:()=>now});
  const data={id:"actor",source:"live",member:{equipment:[]}};
  let reply=()=>json({...data,refreshing:true},{"X-Atlas-Revision":"warming"});
  const requests=[];
  replaceGlobal(t,"fetch",async(_url,options)=>{requests.push(options);return reply();});
  let paints=0;
  const sheet=Object.assign(Object.create(CharacterSheet.prototype),{
    key:"shown",focus:{id:"actor"},source:"live",nextRead:0,paint(){paints++;}
  });
  const refresh=async at=>{
    now=at;
    sheet.refresh();
    await new Promise(resolve=>setImmediate(resolve));
  };
  await refresh(0);
  assert.equal(sheet.nextRead,250);
  assert.equal(paints,1);
  await refresh(249);
  assert.equal(requests.length,1);
  reply=()=>new Response(null,{status:304,headers:{"X-Atlas-Revision":"warming"}});
  await refresh(500);
  assert.equal(sheet.nextRead,750);
  await refresh(1000);
  assert.equal(sheet.nextRead,1500);
  await refresh(2500);
  assert.equal(sheet.nextRead,3500);
  await refresh(4500);
  assert.equal(sheet.nextRead,6500);
  assert.equal(paints,1,"Unchanged pending responses leave the rendered sheet alone");

  reply=()=>json({base:"warming",revision:"ready",ops:[["remove",["refreshing"]]]},
    {"X-Atlas-Revision":"ready","X-Atlas-Delta":"1"});
  await refresh(6500);
  assert.equal(paints,2,"A change to the warmup flag alone updates visible placeholders");
  assert.equal(sheet.nextRead,8500);
  reply=()=>json({...data,refreshing:true},{"X-Atlas-Revision":"new-warmup"});
  await refresh(8500);
  assert.equal(sheet.nextRead,8750);
  reply=()=>new Response(null,{status:503});
  await refresh(8750);
  assert.equal(sheet.nextRead,10750);
  assert.equal(sheet.detailsNeedConfirmation,true);
  const sent=requests.length;
  document.hidden=true;
  await refresh(10750);
  assert.equal(requests.length,sent);
  document.hidden=false;
  sheet.key="";
  await refresh(11250);
  assert.equal(requests.length,sent);
});

test("pending gear keeps its heading and removes unknown slots while verified empty gear uses the slot grid",t=>{
  useTestDocument(t);
  const list=document.createElement("div");
  const equipped={count:document.createElement("small"),list,source:document.createElement("span")};
  const backpack={source:document.createElement("span")};
  const sheet=Object.assign(Object.create(CharacterSheet.prototype),{
    source:"live",focus:{id:"actor"},panes:{equipped,backpack},gearButton:document.createElement("button"),
    restoreTabStop(){},renderLoadout(items){this.rendered=items;list.append(document.createElement("div"));}
  });
  const paint=()=>{
    const gear=sheet.equipmentState();
    sheet.updateEquipment(gear.items);
    sheet.showSource(gear);
  };
  const updatedAt="2026-12-07T01:00:00Z";
  sheet.data={source:"live",updatedAt,refreshing:true,equipmentSource:"pending",member:{}};
  paint();
  assert.equal(list.hidden,true);
  assert.equal(equipped.count.textContent,"");
  assert.equal(equipped.source.textContent,"Reading equipment…");

  sheet.focus.equipment=[{slot:"Helmet",name:"Hat"}];
  paint();
  assert.equal(list.hidden,false);
  assert.equal(equipped.count.textContent,"1");
  assert.equal(equipped.source.textContent,"Last observed");

  sheet.data={source:"live",updatedAt,refreshing:true,equipmentSource:"sampled",equipmentAt:null,
    member:{equipment:[{slot:"Helmet",name:"Earlier hat"}]}};
  paint();
  assert.equal(sheet.rendered[0].name,"Earlier hat");
  assert.equal(equipped.source.textContent,"Last observed","No fresh time can substitute for an unknown equipment time");

  sheet.data={source:"live",updatedAt,equipmentSource:"live",equipmentAt:updatedAt,member:{equipment:[]}};
  paint();
  assert.equal(list.hidden,false);
  assert.equal(equipped.count.textContent,"0");
  assert.deepEqual(sheet.rendered,[]);
  assert.equal(equipped.source.textContent,"From the running game");
});

test("older full art loads keep the newer map portraits without dropping native descriptions",async t=>{
  const before=assetRevision();
  const earlier="a".repeat(24)+".png",newer="b".repeat(24)+".png";
  const rich={version:1,icons:{example:earlier},portraits:{actor:earlier},
    descriptions:{statuses:{native:{description:"Native detail"}}}};
  const light={version:1,icons:{example:newer},portraits:{actor:newer}};
  let finishFull;
  const deferred=new Promise(resolve=>{finishFull=resolve;});
  const requests=[];
  replaceGlobal(t,"fetch",async url=>{
    requests.push(url);
    return url==="/assets/index.json" ? deferred : json(light);
  });
  const full=loadGameAssets();
  await loadGameAssets({view:"map",portraitIcons:["example","example","other key"]});
  assert.deepEqual(requests,["/assets/index.json","/assets/map-index.json?icon=example&icon=other+key"]);
  finishFull(json(rich,{"ETag":"full-1"}));
  await full;
  assert.equal(portraitURL({id:"actor"}),"/assets/"+newer);
  assert.equal(nativeDescription("statuses","native").description,"Native detail");
  assert.equal(assetRevision(),before+2);

  await loadGameAssets({view:"map",portraitIcons:["example"]});
  assert.equal(assetRevision(),before+2);
  assert.equal(nativeDescription("statuses","native").description,"Native detail");
  globalThis.fetch=async ()=>json({version:1,portraits:{},icons:{}});
  await loadGameAssets({view:"map",portraitIcons:["example"]});
  assert.equal(portraitURL({id:"actor",portraitIcon:"example"}),"");
  globalThis.fetch=async url=>{
    requests.push(url);
    return url==="/assets/map-index.json" ? new Response(null,{status:404}) : json(rich,{"ETag":"full-2"});
  };
  await loadGameAssets({view:"map"});
  assert.deepEqual(requests.slice(-2),["/assets/map-index.json","/assets/index.json"]);
  assert.equal(portraitURL({id:"actor"}),"/assets/"+earlier);
});

test("backpack scroll retains one tab stop, reuses the viewport and carries focused or inspected items",t=>{
  useTestDocument(t);
  const list=new TestNode("div"),window=new TestNode("div"),gauge=new TestNode("span");
  document.body.append(list);list.append(window);window.append(gauge);
  list.scrollTop=0;list.clientHeight=75;
  const rows=Array.from({length:20},(_,index)=>({item:{count:1},key:"stack-"+index,location:"Backpack"}));
  const sheet=Object.assign(Object.create(CharacterSheet.prototype),{
    panes:{backpack:{list}},bagWindow:window,bagGauge:gauge,bagRows:rows,
    bagLayout:{columns:1,pitch:50},bagMounted:new Map(),bagRanks:new Map(rows.map(({key},index)=>[key,index])),
    cursor:{},dialog:{open:false},
    itemButton(item,key){
      const button=new TestNode("button");button.style={};button.className="item-button";
      button.dataset.item=key;button.textContent=item.count;
      return button;
    }
  });
  const button=key=>sheet.bagMounted.get(key)?.button;
  const tabStops=()=>[...sheet.bagMounted.values()].filter(({button})=>button.tabIndex===0)
    .map(({button})=>button.dataset.item);
  sheet.renderBagWindow();
  const initial=button("stack-0");
  assert.deepEqual(tabStops(),["stack-0"]);
  list.scrollTop=4;
  sheet.renderBagWindow();
  assert.equal(list.queries,0,"Backpack tab stops use the mounted buttons directly");
  assert.equal(button("stack-0"),initial);
  initial.focus();
  sheet.bagRows=[{...rows[0],item:{count:2}},...rows.slice(1)];
  sheet.renderBagWindow();
  const updated=button("stack-0");
  assert.notEqual(updated,initial);
  assert.equal(updated.textContent,"2");
  assert.equal(document.activeElement,updated);
  list.scrollTop=250;
  sheet.renderBagWindow();
  assert.deepEqual(tabStops(),["stack-0"]);
  assert.equal(button("stack-0"),updated);
  document.body.focus();
  sheet.dialogItem={mode:"backpack",key:"stack-0"};
  sheet.renderBagWindow();
  assert.equal(button("stack-0"),updated);
  assert.deepEqual(tabStops(),["stack-5"]);
  sheet.dialogItem=null;
  sheet.renderBagWindow();
  assert.equal(button("stack-0"),undefined);
  assert.deepEqual(tabStops(),["stack-5"]);
  assert.deepEqual(window.children.slice(1).map(node=>node.dataset.item),
    Array.from({length:6},(_,i)=>"stack-"+(i+3)));
});

test("spellbook updates raw entries only when they supply the observed fallback",t=>{
  useTestDocument(t);
  const root=new TestNode("div");
  document.body.append(root);
  const repertoire={coverage:"complete",groups:{known:[{id:"known",kind:"spell",name:"Native spell"}]}};
  const raw=[{id:"raw",name:"Recorded spell"}],updated=[{id:"raw-2",name:"New recorded spell"}];
  const render=member=>renderRepertoire(root,member,{key:"actor",source:"live",artVersion:1});
  render({repertoire,spells:raw});
  const named=root.find("repertoire-entry-name");
  assert.equal(named.textContent,"Native spell");
  render({repertoire,spells:updated});
  assert(root.find("repertoire-entry-name")===named,"The visible native spell should keep its original node");
  render({repertoire,spells:updated,spellsTruncated:true});
  assert.match(root.find("repertoire-coverage").textContent,/Some entries/);

  const empty={...repertoire,groups:{}};
  render({repertoire:empty,spells:[]});
  assert.equal(root.find("repertoire-entry-name"),undefined);
  render({repertoire:empty,spells:updated});
  const observed=root.find("repertoire-tabs").children.find(tab=>tab.textContent.startsWith("Observed spellbook"));
  assert.equal(observed.hidden,false);
  observed.dispatchEvent(new Event("click"));
  assert.equal(root.find("repertoire-entry-name").textContent,"New recorded spell");
  render({spells:raw});
  assert.equal(root.find("repertoire-entry-name").textContent,"Recorded spell");
});

test("an initial spellbook read displays a pending message until the same empty results are confirmed",t=>{
  useTestDocument(t);
  const root=new TestNode("div");
  document.body.append(root);
  const options={key:"actor",artVersion:1};
  renderRepertoire(root,{}, {...options,pending:true});
  assert.equal(root.find("repertoire-empty").textContent,"Reading spellbook…");
  renderRepertoire(root,{},options);
  assert.match(root.find("repertoire-empty").textContent,/No spellbook entries/);
});
