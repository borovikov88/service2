import {isWork} from './state.js?v=15';
export const groups=[
 {id:'stage1',title:'Этап 1. Строительство чаши',blocks:[['bowl_work','Работы по строительству чаши'],['bowl_materials','Материалы для строительства чаши']]},
 {id:'stage2',title:'Этап 2. Монтаж оборудования и отделка',blocks:[['embedded','Закладные элементы'],['equipment','Оборудование'],['materials','Отделочные материалы'],['installation_work','Отделочные работы, установка закладных и монтаж оборудования'],['extra_materials','Дополнительные материалы'],['extra_work','Дополнительные работы']]},
];
export function groupFor(block,row){
 if(block.id==='options')return isWork(row)?'extra_work':'extra_materials';
 if(isWork(row))return ['construction','construction_materials'].includes(block.id)?'bowl_work':'installation_work';
 if(['construction','construction_materials'].includes(block.id))return 'bowl_materials';
 if(['light_transformer','light_controller'].includes(row.kind))return 'equipment';
 if(row.id==='piping')return 'materials';
 return ['embedded','equipment'].includes(block.id)?block.id:'materials';
}
export function sections(variant){
 const show_title=variant.blocks.some(b=>['construction','construction_materials'].includes(b.id)&&!b.excluded&&b.rows.some(r=>!r.excluded));
 const all=variant.blocks.flatMap(b=>b.rows.map(row=>({...row,source_block:b.id,source_excluded:b.excluded,group:groupFor(b,row)})));
 return groups.map(stage=>({...stage,show_title,blocks:stage.blocks.map(([id,title])=>{
  const order=variant.view_order?.[id]||[],rank=new Map(order.map((rid,i)=>[rid,i]));
  const rows=all.filter(r=>r.group===id).sort((a,b)=>Number(['pvc_embedded','piping'].includes(a.id))-Number(['pvc_embedded','piping'].includes(b.id)) || (rank.get(a.id)??rank.size)-(rank.get(b.id)??rank.size));
  return {id,title,rows,subtotal:rows.filter(r=>!r.source_excluded&&!r.excluded).reduce((s,r)=>s+Number(r.amount||0),0)};
 })}));
}
export function moveViewRow(variant,viewId,rowId,direction){
 const view=sections(variant).flatMap(s=>s.blocks).find(b=>b.id===viewId);if(!view)return false;
 const ids=view.rows.map(r=>r.id),visible=view.rows.map((r,i)=>({r,i})).filter(({r})=>!r.excluded&&!r.source_excluded);
 const from=visible.findIndex(({r})=>r.id===rowId),to=from+direction;
 if(![-1,1].includes(direction)||from<0||to<0||to>=visible.length)return false;
 if(['pvc_embedded','piping'].includes(rowId)||['pvc_embedded','piping'].includes(visible[to].r.id))return false;
 const a=visible[from].i,b=visible[to].i;[ids[a],ids[b]]=[ids[b],ids[a]];
 variant.view_order??={};variant.view_order[viewId]=ids;return true;
}

const pinned=row=>['pvc_embedded','piping'].includes(row.id);
const visible=row=>!row.excluded&&!row.source_excluded;
const viewFor=(variant,viewId)=>sections(variant).flatMap(stage=>stage.blocks).find(block=>block.id===viewId);
function sharedRow(source,sourceRows,sourceVariant,targetRows,targetVariant){
 const exact=targetRows.filter(row=>row.id===source.id);
 if(exact.length)return exact.length===1?exact[0]:null;
 let sourceMatches=[],targetMatches=[];
 if(source.embedded_role&&sourceVariant.embedded_profile&&source.embedded_profile===sourceVariant.embedded_profile&&targetVariant.embedded_profile){
  sourceMatches=sourceRows.filter(row=>row.embedded_role===source.embedded_role&&row.embedded_profile===sourceVariant.embedded_profile);
  targetMatches=targetRows.filter(row=>row.embedded_role===source.embedded_role&&row.embedded_profile===targetVariant.embedded_profile);
 }else if(source.work_code&&isWork(source)){
  sourceMatches=sourceRows.filter(row=>isWork(row)&&row.work_code===source.work_code);
  targetMatches=targetRows.filter(row=>isWork(row)&&row.work_code===source.work_code);
 }
 return sourceMatches.length===1&&targetMatches.length===1?targetMatches[0]:null;
}

// Call once after the source drag finishes. Only the moved row's relative
// position among shared visible rows is copied; hidden slots and row data stay put.
export function syncViewOrder(snapshot,variantKey,viewId,rowId){
 const sourceVariant=snapshot?.variants?.[variantKey];if(!sourceVariant)return false;
 const sourceView=viewFor(sourceVariant,viewId),sourceRows=sourceView?.rows||[];
 const sourceVisible=sourceRows.filter(row=>visible(row)&&!pinned(row));
 const sourceIndex=sourceVisible.findIndex(row=>row.id===rowId);if(sourceIndex<0)return false;
 const source=sourceVisible[sourceIndex];let changed=false;
 for(const [key,targetVariant] of Object.entries(snapshot.variants)){
  if(key===variantKey)continue;
  const targetView=viewFor(targetVariant,viewId);if(!targetView)continue;
  const targetRows=targetView.rows,target=sharedRow(source,sourceRows,sourceVariant,targetRows,targetVariant);
  if(!target||!visible(target)||pinned(target))continue;
  const movable=targetRows.filter(row=>visible(row)&&!pinned(row));
  const from=movable.findIndex(row=>row.id===target.id);
  const anchor=direction=>{
   for(let index=sourceIndex+direction;index>=0&&index<sourceVisible.length;index+=direction){
    const match=sharedRow(sourceVisible[index],sourceRows,sourceVariant,targetRows,targetVariant);
    if(match&&match.id!==target.id&&visible(match)&&!pinned(match))return {index:movable.findIndex(row=>row.id===match.id),distance:Math.abs(index-sourceIndex)};
   }
   return null;
  };
  const before=anchor(-1),after=anchor(1);let to=from;
  if(before&&after&&before.index>after.index){
   // Divergent existing anchor order cannot satisfy both; use the nearest one.
   to=before.distance<=after.distance?before.index+(from>before.index?1:0):after.index-(from<after.index?1:0);
  }else if(before&&from<before.index){
   to=before.index;
  }else if(after&&from>after.index){
   to=after.index;
  }
  if(to===from)continue;
  const reordered=movable.map(row=>row.id);reordered.splice(from,1);reordered.splice(to,0,target.id);
  let index=0;
  const order=targetRows.map(row=>visible(row)&&!pinned(row)?reordered[index++]:row.id);
  targetVariant.view_order??={};targetVariant.view_order[viewId]=order;changed=true;
 }
 return changed;
}
