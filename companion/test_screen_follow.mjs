import {test} from "node:test";
import assert from "node:assert/strict";
import {ScreenFollow} from "./web/screen-follow.js";

const [one,two,ally,pet] = Array.from({length:4},(_,i)=>"abcdf001-0123-0123-0123-0123456789a"+i);
const group=(id,activeId,members)=>({id,activeId,members});
const party=[one,two,ally,pet].map(id=>({id}));
const frame={party,players:[group(one,one,[one,pet]),group(two,two,[two,ally])]};
const storage=()=>{
  const data=new Map();
  return {getItem:k=>data.get(k), setItem:(k,v)=>data.set(k,v), removeItem:k=>data.delete(k)};
};

test("two screens follow distinct controllers despite a common host, switches and swaps",()=>{
  const a=new ScreenFollow(), b=new ScreenFollow();
  for(const v of [a,b])v.update(frame,"co-op",true);
  assert.ok(a.choose(one,frame));assert.ok(b.choose(two,frame));
  const swap={...frame,players:[group(two,ally,[two,ally]),group(one,pet,[one,pet])]};
  for(const v of [a,b])v.update(swap,"co-op",true);
  assert.equal(a.target(swap).id,pet);assert.equal(b.target(swap).id,ally);
  assert.deepEqual(a.ordered(party).map(m=>m.id),[one,pet,two,ally]);
  assert.deepEqual(b.ordered(party).map(m=>m.id),[two,ally,one,pet]);
  assert.deepEqual(party.map(m=>m.id),[one,two,ally,pet]);
  const reassigned={...frame,players:[group(one,ally,[one,ally,pet]),group(two,ally,[two])]};
  for(const v of [a,b])v.update(reassigned,"co-op",true);
  assert.equal(b.target(reassigned).id,two,"transient stale focus cannot select the other player's companion");
  assert.equal(a.leaderOf(ally),one);
  assert.ok(!b.choose(pet,frame));
  assert.equal(b.player,two);
  b.update({party},"co-op",true);
  assert.equal(b.target(frame).id,two);
  b.update(frame,"new-game",true);
  assert.equal(b.target(frame),null);
});

test("one browser can keep separate player choices in different tabs across reloads",t=>{
  const previous=["sessionStorage","localStorage"].map(key=>[key,Object.getOwnPropertyDescriptor(globalThis,key)]);
  t.after(()=>{for(const [key,desc] of previous)if(desc)Object.defineProperty(globalThis,key,desc);else delete globalThis[key];});
  const set=(key,value)=>Object.defineProperty(globalThis,key,{configurable:true,value});
  set("localStorage",storage());
  const a=storage(),b=storage();
  const load=tab=>{
    set("sessionStorage",tab);
    const selection=new ScreenFollow();selection.update(frame,"campaign",true);return selection;
  };
  load(a).choose(two,frame);load(b).choose(one,frame);
  assert.equal(load(a).target(frame).id,two);
  assert.equal(load(b).target(frame).id,one);
  const denied={getItem(){throw Error()}, setItem(){throw Error()}};
  set("localStorage",denied);
  const view=load(denied);
  assert.ok(view.choose(two,frame));assert.equal(view.target(frame).id,two);
});
