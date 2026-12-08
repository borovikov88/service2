import test from 'node:test';import assert from 'node:assert/strict';
import {addRow,emptyRow,rowCopyTargets,copyRowToVariants} from '../static/pool_service/estimates/state.js';
const fixture=()=>({variants:Object.fromEntries(['economy','standard','premium'].map(key=>[key,{blocks:[{id:'options',excluded:true,reason:'old scope',rows:[{...emptyRow('old'),price:'777'}]}]}]))});
test('new row one/all is explicit, clones data and restores only its own row',()=>{
 const original=fixture(),row={...emptyRow('new'),name:'Материал',price:'100',quantity:'2'};
 const one=addRow(original,'economy','options',row);
 assert.equal(one.variants.economy.blocks[0].rows.length,2);
 assert.equal(one.variants.standard.blocks[0].rows.length,1);
 assert.equal(one.variants.economy.blocks[0].excluded,false);
 assert.equal(one.variants.economy.blocks[0].rows[0].excluded,true);
 assert.equal(original.variants.economy.blocks[0].rows.length,1);
 const all=addRow(original,'economy','options',row,true);
 for(const v of Object.values(all.variants)){assert.equal(v.blocks[0].rows.length,2);assert.equal(v.blocks[0].rows[1].price,'100');}
 all.variants.economy.blocks[0].rows[1].specs.flow='20';
 assert.equal(all.variants.premium.blocks[0].rows[1].specs.flow,null);
 assert.equal(row.specs.flow,null);
});
test('capacity or identity conflicts reject the entire all-quote operation',()=>{
 const s=fixture();s.variants.premium.blocks[0].rows=Array.from({length:100},(_,i)=>emptyRow('r'+i));
 const before=structuredClone(s);
 assert.throws(()=>addRow(s,'economy','options',emptyRow('new'),true));assert.deepEqual(s,before);
 assert.throws(()=>addRow(fixture(),'economy','options',emptyRow('old'),true));
});

const copyFixture=()=>{
 const state=fixture();
 state.variants.economy.blocks[0].excluded=false;
 state.variants.economy.blocks[0].rows.push({...emptyRow('added-row'),name:'Дополнительный материал',
  quantity:'3',price:'2400',unit:'меш.',selection_locked:true,
  catalog:{id:'15132',selection:'manual',name:'Стеклянная загрузка',price:'2400'},
  specs:{flow:'7',head:'8',filter_flow:null,backwash_flow:null}});
 return state;
};
test('copy an existing row only to selected quotes, with independent catalog and specs',()=>{
 const state=copyFixture(),before=structuredClone(state);
 const result=copyRowToVariants(state,'economy','options','added-row',['premium']);
 assert.deepEqual(result.variants.economy,before.variants.economy);
 assert.deepEqual(result.variants.standard,before.variants.standard);
 const source=state.variants.economy.blocks[0].rows[1],copy=result.variants.premium.blocks[0].rows[1];
 assert.deepEqual(copy,source);
 assert.equal(result.variants.premium.blocks[0].excluded,false);
 assert.equal(result.variants.premium.blocks[0].rows[0].excluded,true);
 copy.catalog.price='1';copy.specs.flow='100';
 assert.deepEqual(state,before);
 assert.equal(result.variants.economy.blocks[0].rows[1].catalog.price,'2400');
});
test('copy to both other quotes, then report already added without overwriting their edits',()=>{
 const result=copyRowToVariants(copyFixture(),'economy','options','added-row',['standard','premium']);
 result.variants.standard.blocks[0].rows[1].price='3000';
 assert.deepEqual(rowCopyTargets(result,'economy','options','added-row'),[
  {key:'standard',reason:'Позиция уже есть'},{key:'premium',reason:'Позиция уже есть'}]);
 const before=structuredClone(result);
 assert.throws(()=>copyRowToVariants(result,'economy','options','added-row',['standard']));
 assert.deepEqual(result,before);
});
test('copy rejects no selection, own quote, unknown quote and any full destination atomically',()=>{
 const state=copyFixture();
 state.variants.premium.blocks[0].rows=Array.from({length:100},(_,i)=>emptyRow('r'+i));
 const before=structuredClone(state);
 for(const keys of [[],['economy'],['missing'],['standard','premium']]){
  assert.throws(()=>copyRowToVariants(state,'economy','options','added-row',keys));
  assert.deepEqual(state,before);
 }
});
test('existing identity in another block is unavailable, and excluded source cannot be copied',()=>{
 const state=copyFixture();
 state.variants.standard.blocks.push({id:'other',rows:[emptyRow('added-row')]});
 assert.equal(rowCopyTargets(state,'economy','options','added-row')[0].reason,'Позиция уже есть');
 state.variants.economy.blocks[0].rows[1].excluded=true;
 assert.throws(()=>copyRowToVariants(state,'economy','options','added-row',['premium']));
});
