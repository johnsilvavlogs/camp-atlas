import assert from "node:assert/strict";
import test from "node:test";
import {CharacterSheet,bindNativeTooltip,dismissNativeTooltip,loadGameAssets} from "./web/sheet.js";

class Element extends EventTarget {
  constructor() {
    super();this.children=[];this.dataset={};this.attributes=new Map();this.isConnected=true;
    this.style={setProperty(){}};
  }
  get childNodes() {return this.children;}
  setAttribute(key,value) {this.attributes.set(key,String(value));}
  getAttribute(key) {return this.attributes.get(key);}
  removeAttribute(key) {this.attributes.delete(key);}
  append(...children) {this.children.push(...children);}
  replaceChildren(...children) {this.children=children;}
  querySelector(selector) {
    return this.children.find(child=>child.className?.split(" ").includes(selector.slice(1))) ||
      this.children.map(child=>child.querySelector(selector)).find(Boolean);
  }
  matches(selector) {return selector===":focus-visible" && document.activeElement===this;}
  getBoundingClientRect() {return {left:150,right:180,top:150,bottom:180};}
  get offsetWidth() {return 275;}
  get offsetHeight() {return 160;}
  focus() {document.activeElement=this;this.dispatchEvent(new Event("focus"));}
  showModal() {this.open=true;}
  close() {this.open=false;}
  click() {this.dispatchEvent(new Event("click"));this.onclick?.();}
}

const allText=node=>[node.textContent,...node.children.map(allText)].filter(Boolean).join(" ");
const boosts=[{title:"+1 Armour Class",kind:"boost"},{title:"+1 to all saving throws",kind:"boost"}];

test("item hover, focus and inspection show verified gameplay effects before lore",async t=>{
  const body=new Element(),list=new Element(),dialog=new Element();
  const globals={
    document:Object.assign(new EventTarget(),{createElement:()=>new Element(),body,activeElement:body}),
    window:Object.assign(new EventTarget(),{innerWidth:600,innerHeight:500}),
  };
  const catalog={version:1,icons:{},portraits:{},items:{normal:{effects:boosts,weightKg:0.05},
      variant:{effects:[{title:"Verified action",description:"Full authored action.",kind:"spell"}]},
      sword:{baseDamageDice:"1d8",baseDamageType:"Slashing"},armour:{baseArmorClass:11},shield:{baseShieldArmorBonus:2},
      enchanted:{baseDamageDice:"1d6",baseDamageType:"Piercing",weaponEnchantment:1,
        effects:[{title:"+1 Weapon Enchantment",kind:"boost"}]},
      crossbow:{baseDamageDice:"1d12",baseDamageType:"Piercing",weaponEnchantment:2,effects:[
        {title:"Magical weapon",kind:"boost"},
        {title:"Closing Certainty",kind:"passive",description:"While equipped in the main hand.\n\nCritical Hit requirement is reduced by 2."},
        {title:"Deft Passage",kind:"passive",description:"Attack rolls improve.",
          scope:"While equipped in the main hand.\n\nFor playable characters."},
        {title:"Force bolt",kind:"spell",formula:"1d8 Force",description:"Targets one creature.",scope:"While equipped in the main hand."}
      ]},scroll:{effects:[{title:"Tasha's Hideous Laughter",kind:"use",
        description:"On use.\n\nLeave a creature Prone with laughter.\n\nConsumed on use."},{title:"On use.",kind:"use"}]}},
    templates:{base:{statsId:"normal",effects:boosts,description:"Authored ring lore."},
      armour:{statsId:"armour",baseArmorClass:11}}};
  globals.fetch=async()=>({ok:true,json:async()=>catalog});
  for(const [key,value] of Object.entries(globals)){
    const previous=Object.getOwnPropertyDescriptor(globalThis,key);globalThis[key]=value;
    t.after(()=>{if(previous)Object.defineProperty(globalThis,key,previous);else delete globalThis[key];});
  }
  await loadGameAssets();
  const sheet={dialog,cursor:{},panes:{equipped:{list}},restoreTabStop(){},
    inspect(...args){return CharacterSheet.prototype.inspect.call(this,...args);}};
  const item=fields=>CharacterSheet.prototype.itemButton.call(sheet,{name:"Protection ring",templateId:"base",
    value:140,weight:0.05,...fields},"test-ring","Ring","equipped");
  const ring=item({statsId:"normal"});
  assert.equal(ring.querySelector(".equipment-name").textContent,"Protection ring");
  assert.equal(ring.querySelector(".equipment-label").textContent,"Ring");
  assert.equal(ring.querySelector(".equipment-copy").getAttribute("aria-hidden"),"true");
  assert.equal(ring.getAttribute("aria-label"),"Protection ring · Ring");
  ring.dispatchEvent(Object.assign(new Event("pointerenter"),{pointerType:"mouse"}));
  await new Promise(resolve=>setTimeout(resolve,190));
  const popup=body.querySelector(".item-preview");
  const ringText=/Bonuses.*\+1 Armour Class.*\+1 to all saving throws.*Authored ring lore\./;
  assert.equal(popup.hidden,false);
  assert.match(allText(popup),ringText);
  ring.focus();
  assert.equal(popup.getAttribute("role"),"tooltip");
  assert.match(allText(popup),ringText);
  ring.click();
  assert.equal(popup.hidden,true);
  assert.match(allText(dialog),ringText);
  assert.match(allText(dialog),/Value 140 gp.*Weight 0.05 kg/);
  dialog.close();

  const weightless=item({statsId:"normal",count:11,weight:0});
  weightless.click();
  assert.match(allText(dialog),/Stack size 11.*Weight 0 kg/);
  assert.doesNotMatch(allText(dialog),/Unit weight/);
  dialog.close();

  const variant=item({statsId:"variant"});
  variant.focus();
  assert.match(allText(popup),/Granted actions.*Verified action.*Full authored action/);
  assert.doesNotMatch(allText(popup),/\+1 Armour Class/);
  variant.click();
  assert.match(allText(dialog),/Granted actions.*Verified action.*Full authored action/);
  assert.doesNotMatch(allText(dialog),/\+1 Armour Class/);
  dialog.close();

  const unknown=item({statsId:"uncatalogued"});unknown.focus();
  assert.equal(popup.dataset.itemMechanics,"false");
  assert.match(allText(popup),/Authored ring lore/);
  assert.doesNotMatch(allText(popup),/Bonuses|Granted actions/);

  const sword=item({statsId:"sword",templateId:null,name:"Ordinary sword"});
  sword.dispatchEvent(Object.assign(new Event("pointerenter"),{pointerType:"mouse"}));
  await new Promise(resolve=>setTimeout(resolve,190));
  assert.match(allText(popup),/Base damage 1d8 Slashing/);
  for(const [statsId,mechanics] of [["sword",/Base damage 1d8 Slashing/],
    ["armour",/Base armour class 11/],["shield",/Shield AC bonus \+2/]]){
    const piece=item({statsId,templateId:null,name:"Plain gear"});piece.focus();
    assert.match(allText(popup),mechanics);
    assert.doesNotMatch(allText(popup),/Bonuses/);
    piece.click();assert.match(allText(dialog),mechanics);dialog.close();
  }

  const enchanted=item({statsId:"enchanted",templateId:null});enchanted.focus();
  assert.match(allText(popup),/Base damage 1d6 Piercing.*Weapon enchantment \+1/);
  assert.equal(allText(popup).match(/weapon enchantment/gi).length,1);
  enchanted.click();assert.equal(allText(dialog).match(/weapon enchantment/gi).length,1);dialog.close();

  const crossbow=item({statsId:"crossbow",templateId:null,name:"Passing Echo"});crossbow.focus();
  const crossbowText=/Base damage 1d12 Piercing.*Weapon enchantment \+2.*Passives While equipped in the main hand\..*Closing Certainty.*Critical Hit requirement is reduced by 2.*Deft Passage.*Attack rolls improve\..*For playable characters\..*Force bolt.*1d8 Force.*Targets one creature.*While equipped in the main hand\..*Magical weapon/;
  assert.match(allText(popup),crossbowText);
  assert.equal(allText(popup).match(/While equipped in the main hand\./g).length,2);
  crossbow.click();assert.match(allText(dialog),crossbowText);dialog.close();

  const scroll=item({statsId:"scroll",templateId:null,name:"Laughter scroll"});scroll.focus();
  assert.match(allText(popup),/Tasha's Hideous Laughter.*Leave a creature Prone with laughter.*Consumed on use/);
  assert.equal(popup.querySelector(".item-effect-scope").textContent,"Consumed on use.");
  scroll.click();assert.match(allText(dialog),/Leave a creature Prone with laughter.*Consumed on use/);dialog.close();

  // Crossing a neighbouring tile on the way to the scrollport does not replace the active preview.
  crossbow.dispatchEvent(Object.assign(new Event("pointerenter"),{pointerType:"mouse"}));
  await new Promise(resolve=>setTimeout(resolve,190));
  crossbow.dispatchEvent(new Event("pointerleave"));
  scroll.dispatchEvent(Object.assign(new Event("pointerenter"),{pointerType:"mouse"}));
  popup.dispatchEvent(new Event("pointerenter"));
  await new Promise(resolve=>setTimeout(resolve,190));
  assert.equal(popup.hidden,false);
  assert.match(allText(popup),crossbowText);

  const scoped=item({statsId:"scoped",templateId:null,effects:[
    {title:"+1 Armour Class",kind:"boost",scope:"While carried."},
    {title:"+1 Armour Class",kind:"boost",scope:"While equipped in the off hand."}
  ]});
  scoped.focus();
  assert.equal(popup.querySelector(".item-effect-context"),undefined);
  assert.match(allText(popup),/\+1 Armour Class While carried\..*\+1 Armour Class While equipped in the off hand\./);

  const costume=item({statsId:"costume",templateId:"armour"});costume.focus();
  assert.equal(popup.dataset.itemMechanics,"false");
  assert.doesNotMatch(allText(popup),/Base damage|Base armour class|Shield AC bonus|Bonuses/);

  const condition=new Element();
  bindNativeTooltip(condition,{title:"Verified condition",description:"Native condition description."});
  condition.focus();
  assert.equal(popup.dataset.itemMechanics,"false");
  assert.match(allText(popup),/Native condition description/);
  dismissNativeTooltip();
});
