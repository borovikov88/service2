import test from 'node:test';
import assert from 'node:assert/strict';
import {emptyRow} from '../static/pool_service/estimates/state.js';
import {DEFAULT_TABLE_LINKS, tableLinked, setTableLinked, linkedRowTargets, applyLinkedRowChange,
 applyLinkedAdd, applyLinkedRowExcluded, applyLinkedTableExcluded} from '../static/pool_service/estimates/table-links.js';

const work=(id='install',extra={})=>({...emptyRow(id),kind:'work',work_code:'install',price:'10',...extra});
const item=(id='pump',extra={})=>({...emptyRow(id),price:'100',...extra});
const fixture=()=>({variants:Object.fromEntries(['economy','standard','premium'].map(key=>[key,{embedded_profile:key,
 blocks:[{id:'construction',excluded:false,reason:'',rows:[work('bowl',{work_code:'bowl'})]},
 {id:'construction_materials',excluded:false,reason:'',rows:[item('sand')]},
 {id:'embedded',excluded:false,reason:'',rows:[]},
 {id:'equipment',excluded:false,reason:'',rows:[work(),item()]},
 {id:'finish',excluded:false,reason:'',rows:[]},{id:'options',excluded:false,reason:'',rows:[]}]}]))});
const block=(s,key='economy',id='equipment')=>s.variants[key].blocks.find(b=>b.id===id);
const row=(s,key='economy',id='install',bid='equipment')=>block(s,key,bid).rows.find(r=>r.id===id);
function change(s,after,bid='equipment',id='install'){
 const before=structuredClone(row(s,'economy',id,bid));
 Object.assign(row(s,'economy',id,bid),after);
 return applyLinkedRowChange(s,'economy',bid,before,row(s,'economy',id,bid));
}

test('four default links are closed and toggling a link never copies existing data',()=>{
 const s=fixture(),before=structuredClone(s.variants);
 assert.deepEqual(Object.keys(DEFAULT_TABLE_LINKS).filter(k=>tableLinked(s,k)).sort(),['bowl_materials','bowl_work','extra_work','installation_work']);
 assert.equal(tableLinked(s,'equipment'),false);
 setTableLinked(s,'equipment',true);setTableLinked(s,'bowl_work',false);
 assert.deepEqual(s.variants,before);
 assert.equal(tableLinked(JSON.parse(JSON.stringify(s)),'equipment'),true);
 assert.equal(tableLinked(s,'bowl_work'),false);
 assert.throws(()=>setTableLinked(s,'__proto__',true));
 assert.throws(()=>setTableLinked(s,'equipment','false'));
});

test('an unchanged source does not recreate a counterpart deleted from another quote',()=>{
 const s=fixture();block(s,'standard').rows=block(s,'standard').rows.filter(r=>r.id!=='install');
 const before=structuredClone(row(s)),expected=structuredClone(s);
 const result=applyLinkedRowChange(s,'economy','equipment',before,row(s));
 assert.equal(result,s);assert.deepEqual(result,expected);
 assert.equal(row(result,'standard'),undefined);
});

test('computed-only updates and nested numeric formatting do not recreate missing counterparts',()=>{
 const s=fixture();block(s,'standard').rows=block(s,'standard').rows.filter(r=>r.id!=='install');
 row(s).price='10.00';row(s).specs={flow:'8.000',head:'10.000'};
 const before=structuredClone(row(s));
 Object.assign(row(s),{price:'10',specs:{flow:'8',head:'10'},amount:'999',compatibility:{message:'recomputed'},selection_note:'Computed note'});
 const expected=structuredClone(s),result=applyLinkedRowChange(s,'economy','equipment',before,row(s));
 assert.equal(result,s);assert.deepEqual(result,expected);
 assert.equal(row(result,'standard'),undefined);
});

test('quantity changes preserve another quote product, frozen price, nested facts and computed fields',()=>{
 const s=fixture();
 for(const [key,v]of Object.entries(s.variants)){
  const r=row(s,key);r.catalog={id:key,price:'90',selection:'auto',filter_loading:{quartz_kg:key}};
  r.brand=key;r.price=key==='economy'?'10':'90';r.amount='200';r.compatibility={message:key};
 }
 const result=change(s,{quantity:'3',catalog:{...row(s).catalog,selection:'manual'},amount:'999',compatibility:{message:'source'}});
 for(const key of ['standard','premium']){
  const r=row(result,key);assert.equal(r.quantity,'3');assert.equal(r.price,'90');assert.equal(r.brand,key);
  assert.equal(r.catalog.id,key);assert.equal(r.catalog.price,'90');assert.equal(r.catalog.selection,'manual');
  assert.equal(r.catalog.filter_loading.quartz_kg,key);assert.equal(r.amount,'200');assert.equal(r.compatibility.message,key);
 }
 assert.equal(row(s,'standard').quantity,'1');
});

test('nested changes copy only the changed value and manual rates do not change target quantities',()=>{
 const s=fixture();row(s).specs={flow:'8',head:'10'};row(s,'standard').specs={flow:'12',head:'20'};
 row(s,'standard').quantity='9';
 const result=change(s,{specs:{flow:'0',head:'10'},price:null,unit_price_manual:true});
 assert.deepEqual(row(result,'standard').specs,{flow:'0',head:'20'});
 assert.equal(row(result,'standard').quantity,'9');assert.equal(row(result,'standard').price,null);
 assert.equal(row(result,'standard').unit_price_manual,true);
});

test('form number formatting is not a price or specification edit when only quantity changes',()=>{
 const s=fixture();row(s).price='10.00';row(s).specs={flow:'8.000',head:'10.000'};
 row(s,'standard').price='500.00';row(s,'standard').specs={flow:'12',head:'20'};
 const result=change(s,{quantity:'3',price:'10',specs:{flow:'8',head:'10'}});
 assert.equal(row(result,'standard').quantity,'3');assert.equal(row(result,'standard').price,'500.00');
 assert.deepEqual(row(result,'standard').specs,{flow:'12',head:'20'});
 const exact=fixture();row(exact).quantity='1.0000000000000000000000001';
 const changed=change(exact,{quantity:'1.0000000000000000000000002'});
 assert.equal(row(changed,'standard').quantity,'1.0000000000000000000000002');
});

test('an explicit new product adopts its complete identity even if a source price or brand did not change',()=>{
 const s=fixture();row(s).catalog={id:'1',selection:'manual'};row(s).brand='A';
 row(s,'standard').brand='B';row(s,'standard').price='500';row(s,'standard').catalog={id:'2'};
 const result=change(s,{name:'Chosen unit',brand:'A',price:'10',catalog:{id:'3',selection:'manual'},specs:{flow:'7'}});
 assert.equal(row(result,'standard').id,'install');assert.equal(row(result,'standard').brand,'A');
 assert.equal(row(result,'standard').price,'10');assert.equal(row(result,'standard').catalog.id,'3');
 row(result,'standard').catalog.id='changed';assert.equal(row(result,'premium').catalog.id,'3');
});

test('a new product resets product-owned facts even when their source values did not change',()=>{
 const s=fixture();
 Object.assign(row(s),{catalog:{id:'1'},level_status:'unknown',level_evidence:'',heating_type:'electric',media_sand_mass_fallback:false});
 Object.assign(row(s,'standard'),{catalog:{id:'2'},level_status:'included',level_evidence:'Old product confirmation',
  heating_type:'exchanger',media_sand_mass_fallback:true,quantity:'9',heating_parent:'own_heater',filter_parent:'own_filter'});
 const result=change(s,{catalog:{id:'3'}}),target=row(result,'standard');
 assert.equal(target.catalog.id,'3');assert.equal(target.level_status,'unknown');assert.equal(target.level_evidence,'');
 assert.equal(target.heating_type,'electric');assert.equal(target.media_sand_mass_fallback,false);
 assert.equal(target.quantity,'9');assert.equal(target.heating_parent,'own_heater');assert.equal(target.filter_parent,'own_filter');
});

test('semantic work matching crosses physical blocks inside one displayed table',()=>{
 const s=fixture();block(s,'standard').rows=block(s,'standard').rows.filter(r=>r.id!=='install');
 block(s,'standard','finish').rows.push(work('different_work_id'));
 const targets=linkedRowTargets(s,'economy','equipment','install');
 assert.equal(targets.find(t=>t.variant==='standard').blockId,'finish');
 const result=change(s,{quantity:'7'});
 assert.equal(row(result,'standard','different_work_id','finish').quantity,'7');
 assert.equal(row(result,'standard','different_work_id','finish').id,'different_work_id');
});

test('embedded matching preserves each active profile and ignores an old exact-id row',()=>{
 const s=fixture();setTableLinked(s,'embedded',true);
 for(const key of Object.keys(s.variants))block(s,key,'embedded').rows=[item('skimmer_'+key,{kind:'skimmer',embedded_role:'skimmer',embedded_profile:key})];
 block(s,'standard','embedded').rows.push(item('skimmer_economy',{kind:'skimmer',embedded_role:'skimmer',embedded_profile:'economy',excluded:true}));
 const result=change(s,{quantity:'4'},'embedded','skimmer_economy');
 assert.equal(row(result,'standard','skimmer_standard','embedded').quantity,'4');
 assert.equal(row(result,'standard','skimmer_standard','embedded').embedded_profile,'standard');
 assert.equal(row(result,'standard','skimmer_economy','embedded').quantity,'1');
 assert.equal(row(result,'standard','skimmer_economy','embedded').excluded,true);
});

test('a missing counterpart is added as an independent manual copy without derived amounts',()=>{
 const s=fixture();block(s,'standard').rows=block(s,'standard').rows.filter(r=>r.id!=='install');
 row(s).amount='999';row(s).compatibility={message:'computed'};row(s).auto_quantity=true;row(s).basis='volume';
 row(s).catalog={id:'1',selection:'auto',facts:{nested:true}};
 const result=change(s,{quantity:'8'}),added=row(result,'standard');
 assert.equal(added.quantity,'8');assert.equal(added.auto_quantity,false);assert.equal(added.unit_price_manual,true);
 assert.equal(added.selection_locked,true);assert.equal(added.catalog.selection,'manual');
 assert.equal('amount'in added,false);assert.equal('compatibility'in added,false);
 added.catalog.facts.nested=false;assert.equal(row(result).catalog.facts.nested,true);
});

test('missing embedded counterparts map a manual copy to the receiving profile',()=>{
 const s=fixture();setTableLinked(s,'embedded',true);
 block(s,'economy','embedded').rows.push(item('skimmer_economy',{kind:'skimmer',embedded_role:'skimmer',embedded_profile:'economy'}));
 const result=change(s,{quantity:'2'},'embedded','skimmer_economy');
 assert.equal(row(result,'standard','skimmer_economy','embedded').embedded_profile,'standard');
 assert.equal(row(result,'premium','skimmer_economy','embedded').embedded_profile,'premium');
});

test('matching never crosses another displayed table and a collision fails without partial propagation',()=>{
 const s=fixture();block(s,'premium').rows=block(s,'premium').rows.filter(r=>r.id!=='install');
 block(s,'premium','options').rows.push(work('install'));
 const before=structuredClone(s);const srcBefore=structuredClone(row(s));row(s).quantity='8';
 assert.throws(()=>applyLinkedRowChange(s,'economy','equipment',srcBefore,row(s)),/другой таблице/);
 assert.deepEqual(s.variants.standard,before.variants.standard);assert.deepEqual(s.variants.premium,before.variants.premium);
});

test('full destination and ambiguous semantic work matches fail atomically',()=>{
 const s=fixture();block(s,'premium').rows=Array.from({length:100},(_,i)=>item('p'+i));
 const previous=structuredClone(row(s));row(s).quantity='2';
 assert.throws(()=>applyLinkedRowChange(s,'economy','equipment',previous,row(s)),/максимум 100/);
 assert.equal(row(s,'standard').quantity,'1');
 block(s,'premium').rows=[work('first'),work('second')];
 assert.throws(()=>linkedRowTargets(s,'economy','equipment','install'),/несколько/);
});

test('add respects the table link and validates every destination before returning a candidate',()=>{
 const s=fixture();const extra=work('new_work');
 const result=applyLinkedAdd(s,'economy','equipment',extra);
 assert.ok(Object.keys(result.variants).every(k=>row(result,k,'new_work')));
 assert.ok(Object.keys(s.variants).every(k=>!row(s,k,'new_work')));
 const only=applyLinkedAdd(s,'economy','equipment',item('new_equipment'));
 assert.ok(row(only,'economy','new_equipment'));assert.equal(row(only,'standard','new_equipment'),undefined);
 block(s,'premium').rows=Array.from({length:100},(_,i)=>item('p'+i));
 assert.throws(()=>applyLinkedAdd(s,'economy','equipment',extra),/максимум 100/);
 assert.equal(row(s,'economy','new_work'),undefined);
});

test('row exclusions follow semantic matches and restoration preserves excluded siblings',()=>{
 const s=fixture();block(s,'standard').excluded=true;
 const result=applyLinkedRowExcluded(s,'economy','equipment','install',false);
 assert.equal(block(result,'standard').excluded,false);assert.equal(row(result,'standard','pump').excluded,true);
 const excluded=applyLinkedRowExcluded(result,'economy','equipment','install',true);
 assert.ok(Object.keys(excluded.variants).every(k=>row(excluded,k).excluded));
 assert.equal(row(s).excluded,false);
});

test('table exclusions operate on the displayed group and restore only exclusions made by that action',()=>{
 const s=fixture();row(s,'standard').excluded=true;row(s,'standard').reason='Earlier manual choice';
 block(s,'premium','finish').rows.push(work('finish_job',{work_code:'finish'}));
 let result=applyLinkedTableExcluded(s,'economy','installation_work',true);
 assert.equal(row(result,'premium','finish_job','finish').excluded,true);
 assert.ok(Object.keys(result.variants).every(k=>!row(result,k,'pump').excluded));
 result=applyLinkedTableExcluded(result,'economy','installation_work',false);
 assert.equal(row(result).excluded,false);assert.equal(row(result,'standard').excluded,true);
 assert.equal(row(result,'standard').reason,'Earlier manual choice');
 setTableLinked(s,'installation_work',false);
 const single=applyLinkedTableExcluded(s,'economy','installation_work',true);
 assert.equal(row(single,'premium').excluded,false);
});

test('editing kind uses the lock and counterpart table before the row moves groups',()=>{
 const s=fixture();const result=change(s,{kind:'other'});
 assert.equal(row(result,'standard').kind,'other');
 setTableLinked(s,'installation_work',false);
 assert.equal(linkedRowTargets(s,'economy','equipment','pump').length,0);
});
