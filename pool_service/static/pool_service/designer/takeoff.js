const PoolTakeoff=(()=>{
  function make(m){
    const q=m.q,b=m.b,s=m.s,room=m.ext,h=room?.hatch;
    const round=n=>Number(n.toFixed(7));
    const numbers=obj=>Object.fromEntries(Object.entries(obj).map(([k,n])=>[k,round(n)]));
    const depths=m.inner.flatMap(part=>part.r.flat().map(p=>PoolGeometry.z(part.v,p)));
    const cut=PoolLiner.of(m);
    const stock=(s,net)=>numbers({width:s.width,roll_length:s.length,rolls:s.rolls.length,linear:s.linear,area:s.area,net});
    return {
      format:'aqualine.pool-takeoff/3',liner:cut?{direction:cut.direction,base:stock(cut.base,q.finish),grip:stock(cut.grip,cut.grip.net),angle:numbers(cut.angle),strip_length:round(cut.strip.total)}:null,title:s.name,client:s.client,pool_type:s.type,finish:s.liningMaterial,
      dimensions:numbers({length:b.x1-b.x0,width:b.y1-b.y0,depth_min:Math.min(...depths),depth_max:Math.max(...depths),freeboard:-m.top,wall:s.wall/1000,slab:s.slab/1000}),
      geometry:numbers({volume:q.water,surface:q.plan,perimeter:q.per,floor_area:q.floors,side_area:q.side,finish_area:q.finish,slab_concrete:q.floorSlab,wall_concrete:q.wall,step_web:q.web,fill:q.fill,stairs:q.stairV,pit:q.pitConcrete,gutter_concrete:q.gutter,room_concrete:q.external,concrete_total:q.total,gutter_length:q.gLength,gutter_area:q.gFinish}),
      hydraulics:{mode:s.flowMode,...numbers({flow:m.fittings.flow,hours:m.fittings.hours,jet_flow:s.jetFlow,skimmer_flow:s.skimFlow})},
      fittings:PoolFittings.rows(m).map(f=>({kind:f.kind,quantity:f.quantity,...(f.steps?{steps:f.steps}:{})})),
      sump:room?.sump?numbers({length:room.sump.length,width:room.sump.width,depth:room.sump.depth,wall:room.sump.wall,slab:room.sump.base,along:s.sumpAlong,across:s.sumpAcross,concrete:room.sump.concrete}):null,
      hatch:h?{quantity:1,length:round(h.length),width:round(h.width)}:null
    };
  }
  return {make};
})();
