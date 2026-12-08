import test from 'node:test';import assert from 'node:assert/strict';
import {sections,moveViewRow,syncViewOrder} from '../static/pool_service/estimates/layout.js';
const row=(id,kind='work',extra={})=>({id,kind,excluded:false,amount:'100',...extra});
const fixture=()=>({blocks:[{id:'construction',excluded:false,rows:[row('bowl')]},{id:'embedded',excluded:false,rows:[row('install'),row('hidden','work',{excluded:true}),row('inlet','inlet')]},{id:'equipment',excluded:false,rows:[row('commission'),row('piping','other')]},{id:'finish',excluded:false,rows:[row('finish'),row('liner','other')]}]});
test('two stages have exactly two then six tables and unified works',()=>{
 const v=fixture(),s=sections(v);assert.deepEqual(s.map(x=>x.blocks.length),[2,6]);
 assert.deepEqual(s[1].blocks[3].rows.map(r=>r.id),['install','hidden','commission','finish']);
 assert.deepEqual(s[1].blocks[2].rows.map(r=>r.id),['liner','piping']);
});
test('move across sources within unified work table preserves hidden slots and source data',()=>{
 const v=fixture(),before=structuredClone(v.blocks);
 assert.ok(moveViewRow(v,'installation_work','install',1));
 assert.deepEqual(sections(v)[1].blocks[3].rows.map(r=>r.id),['commission','hidden','install','finish']);
 assert.deepEqual(v.blocks,before);assert.equal(moveViewRow(v,'materials','install',1),false);
 const copy=JSON.parse(JSON.stringify(v));assert.deepEqual(sections(copy),sections(v));
});
test('additional tables separate materials and works; every construction row stays in stage one',()=>{
 const v=fixture();v.blocks.push({id:'options',rows:[row('extra','other'),row('extra_job')]});
 v.blocks[0].rows.push(row('transport','work',{work_code:'construction_transport'}));
 const s=sections(v);
 assert.deepEqual(s[0].blocks[0].rows.map(r=>r.id),['bowl','transport']);
 assert.deepEqual(s[1].blocks[4].rows.map(r=>r.id),['extra']);
 assert.deepEqual(s[1].blocks[5].rows.map(r=>r.id),['extra_job']);
 assert.equal(s.flatMap(s=>s.blocks).flatMap(b=>b.rows).length,v.blocks.flatMap(b=>b.rows).length);
});
test('both captions disappear with all construction rows excluded and return with one row',()=>{
 const v=fixture();v.blocks[0].rows.forEach(r=>r.excluded=true);
 assert.deepEqual(sections(v).map(s=>s.show_title),[false,false]);
 v.blocks[0].rows[0].excluded=false;
 assert.deepEqual(sections(v).map(s=>s.show_title),[true,true]);
 v.blocks[0].excluded=true;
 assert.deepEqual(sections(v).map(s=>s.show_title),[false,false]);
});

const equipment=ids=>({blocks:[{id:'equipment',rows:ids.map(id=>row(id,'other',{quantity:'2',price:'35'}))}]});
const order=(variant,viewId='equipment')=>sections(variant).flatMap(stage=>stage.blocks).find(block=>block.id===viewId).rows.map(row=>row.id);
test('finished drags synchronize both directions across quotes independently of table locks',()=>{
 for(const [id,direction,count,expected] of [['B',1,2,['A','X','C','D','B']],['D',-1,2,['A','X','D','B','C']]]){
  const snapshot={variants:{economy:equipment(['A','B','C','D']),standard:equipment(['A','X','B','C','D']),premium:equipment(['A','B','C','D'])},table_links:{equipment:false}};
  for(let step=0;step<count;step++)assert.equal(moveViewRow(snapshot.variants.economy,'equipment',id,direction),true);
  const blocks=structuredClone(Object.fromEntries(Object.entries(snapshot.variants).map(([key,v])=>[key,v.blocks])));
  assert.equal(syncViewOrder(snapshot,'economy','equipment',id),true);
  assert.deepEqual(order(snapshot.variants.standard),expected);
  assert.deepEqual(order(snapshot.variants.premium),order(snapshot.variants.economy));
  for(const [key,v] of Object.entries(snapshot.variants))assert.deepEqual(v.blocks,blocks[key]);
  assert.equal(syncViewOrder(snapshot,'economy','equipment',id),false);
 }
});
test('missing neighbors use common anchors rather than the source index and never create rows',()=>{
 const snapshot={variants:{economy:equipment(['A','S1','S2','C','B','D']),standard:equipment(['B','T','A','D']),premium:equipment(['A','D']),isolated:equipment(['B','T'])}};
 const before=structuredClone(snapshot);
 assert.equal(syncViewOrder(snapshot,'economy','equipment','B'),true);
 assert.deepEqual(order(snapshot.variants.standard),['T','A','B','D']);
 assert.deepEqual(snapshot.variants.premium,before.variants.premium);
 assert.deepEqual(snapshot.variants.isolated,before.variants.isolated);
 // A source-only neighbor does not disturb an already correct relative order.
 assert.equal(syncViewOrder(snapshot,'economy','equipment','B'),false);
});
test('divergent preexisting anchor order uses the nearest common anchor deterministically',()=>{
 for(const [source,target,expected] of [[['P','B','N'],['N','B','P'],['N','P','B']],[['P','S','B','N'],['N','B','X','P'],['B','N','X','P']]]){
  const snapshot={variants:{economy:equipment(source),standard:equipment(target)}};
  assert.equal(syncViewOrder(snapshot,'economy','equipment','B'),true);
  assert.deepEqual(order(snapshot.variants.standard),expected);
  assert.equal(syncViewOrder(snapshot,'economy','equipment','B'),false);
 }
});
test('shared reordering preserves excluded row/block slots, unrelated tables and amounts',()=>{
 const snapshot={variants:{economy:fixture(),standard:fixture()}};
 for(const variant of Object.values(snapshot.variants)){
  variant.blocks.find(block=>block.id==='equipment').excluded=true;
  variant.view_order={materials:['piping','liner']};
 }
 const blocks=structuredClone(snapshot.variants.standard.blocks),materials=structuredClone(snapshot.variants.standard.view_order.materials);
 assert.equal(moveViewRow(snapshot.variants.economy,'installation_work','finish',-1),true);
 assert.equal(syncViewOrder(snapshot,'economy','installation_work','finish'),true);
 assert.deepEqual(order(snapshot.variants.standard,'installation_work'),['finish','hidden','commission','install']);
 assert.deepEqual(snapshot.variants.standard.blocks,blocks);
 assert.deepEqual(snapshot.variants.standard.view_order.materials,materials);
 snapshot.variants.standard.blocks.find(block=>block.id==='finish').rows[0].excluded=true;
 const hidden=structuredClone(snapshot.variants.standard);
 assert.equal(syncViewOrder(snapshot,'economy','installation_work','finish'),false);
 assert.deepEqual(snapshot.variants.standard,hidden);
});
test('both pinned material rows remain last and cannot be shared moved rows',()=>{
 for(const [viewId,blockId,pinnedId] of [['embedded','embedded','pvc_embedded'],['materials','finish','piping']]){
  const make=()=>({blocks:[{id:blockId,rows:['A','B',pinnedId].map(id=>row(id,'other'))}]});
  const snapshot={variants:{economy:make(),standard:make()}};
  assert.equal(moveViewRow(snapshot.variants.economy,viewId,'B',-1),true);
  assert.equal(syncViewOrder(snapshot,'economy',viewId,'B'),true);
  assert.deepEqual(order(snapshot.variants.standard,viewId),['B','A',pinnedId]);
  assert.equal(syncViewOrder(snapshot,'economy',viewId,pinnedId),false);
 }
});
test('matching uses unique profile roles or work codes within the same view',()=>{
 const embedded=(profile,ids)=>({embedded_profile:profile,blocks:[{id:'embedded',rows:ids.map(([id,role])=>row(id,'inlet',{embedded_role:role,embedded_profile:profile}))}]});
 const snapshot={variants:{economy:embedded('plastic',[['skimmer-plastic','skimmer'],['inlet-plastic','inlet']]),standard:embedded('steel',[['inlet-steel','inlet'],['skimmer-steel','skimmer']])}};
 assert.equal(syncViewOrder(snapshot,'economy','embedded','inlet-plastic'),true);
 assert.deepEqual(order(snapshot.variants.standard,'embedded'),['skimmer-steel','inlet-steel']);
 const work=(suffix,codes)=>({blocks:[{id:'equipment',rows:codes.map(code=>row(code+suffix,'work',{work_code:code}))}]});
 const works={variants:{economy:work('-e',['heat','plaster']),standard:work('-s',['plaster','heat'])}};
 assert.equal(syncViewOrder(works,'economy','installation_work','plaster-e'),true);
 assert.deepEqual(order(works.variants.standard,'installation_work'),['heat-s','plaster-s']);
 const ambiguous={variants:{economy:work('-e',['heat','plaster']),standard:work('-s',['plaster','heat','plaster'])}};
 ambiguous.variants.standard.blocks[0].rows[2].id='another-plaster-s';
 const before=structuredClone(ambiguous);
 assert.equal(syncViewOrder(ambiguous,'economy','installation_work','plaster-e'),false);
 assert.deepEqual(ambiguous,before);
});
test('exact ID wins over role fallback and matching never crosses table boundaries',()=>{
 const source={embedded_profile:'plastic',blocks:[{id:'embedded',rows:[row('anchor','inlet'),row('shared','inlet',{embedded_role:'inlet',embedded_profile:'plastic'})]}]};
 const target={embedded_profile:'steel',blocks:[{id:'embedded',rows:[row('shared','inlet'),row('anchor','inlet'),row('role-only','inlet',{embedded_role:'inlet',embedded_profile:'steel'})]},{id:'equipment',rows:[row('shared','other')]}]};
 const snapshot={variants:{economy:source,standard:target}},other=structuredClone(target.blocks[1]);
 assert.equal(syncViewOrder(snapshot,'economy','embedded','shared'),true);
 assert.deepEqual(order(target,'embedded'),['anchor','shared','role-only']);
 assert.deepEqual(target.blocks[1],other);
 assert.equal(syncViewOrder(snapshot,'economy','missing','shared'),false);
 assert.equal(syncViewOrder(snapshot,'missing','embedded','shared'),false);
});
