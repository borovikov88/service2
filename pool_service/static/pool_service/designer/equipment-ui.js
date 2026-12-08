const PoolEquipmentPlan=(()=>{
  const glyphs={
    floorReturn:'<circle r="5"/><circle r="1.7" class="solid"/>',
    wallReturn:'<path d="M-5 4 0 -5 5 4Z"/>',
    skimmer:'<rect x="-7" y="-4" width="14" height="8" rx="1"/><path d="M-4 0H4"/>',
    light:'<circle r="4" class="lamp-face"/><path d="M0 -8v2M0 6v2M-8 0h2M6 0h2m-11.5 -5.5 1.5 1.5m8 8 1.5 1.5m0 -11-1.5 1.5m-8 8-1.5 1.5"/>',
    suction:'<circle r="5"/><path d="m-3 -3 6 6m-6 0 6 -6"/>',
    drain:'<rect x="-5" y="-5" width="10" height="10" rx="2"/><path d="M-2.5 -3v6M0 -3v6M2.5 -3v6"/>',
    ladder:'<path d="M-5 -7v14M5 -7v14M-5 -4H5M-5 0H5M-5 4H5"/>'
  };
  function draw(svg,m,map,ui){
    const live=svg.id==='drawing',layer=PoolPlan.node(svg,'g',{'class':'fitting-layer'}),pick=live&&ui.mode==='select'&&ui.zoneEdit<0;
    const active=pick&&m.fittings.items.find(f=>f.id===ui.fittingId);
    if(active&&Number.isInteger(active.edge)){
      const e=m.edges[active.edge],tag=PoolPlan.node(layer,'g',{'pointer-events':'none','class':'wall-anchor-guide'});
      const n=Math.max(1,Math.ceil(e.n*active.t)),segment=Array.from({length:n+1},(_,i)=>map.project(e.at(active.t*i/n)));
      PoolPlan.node(tag,'polyline',{points:segment.map(p=>p.join(',')).join(' '),fill:'none',stroke:'#9a662b','stroke-width':2,'stroke-dasharray':'4 3'});
      const [x,y]=segment[0];PoolPlan.node(tag,'circle',{cx:x,cy:y,r:3,fill:'#9a662b'});
      const [mx,my]=map.project(e.at(active.t/2)),normal=active.inward;
      if(active.along*map.k>28)PoolPlan.node(tag,'text',{x:mx+normal[0]*15,y:my+normal[1]*15+3,'text-anchor':'middle'},PoolDraw.fmt(active.along,3)+' м');
    }
    for(const f of m.fittings.items){
      const xy=map.project(f.p),label=PoolFittings.catalog[f.kind].name+(f.steps?' · '+f.steps+' ступ.':'');
      const g=PoolPlan.node(layer,'g',{'class':'fitting'+(pick&&ui.fittingId===f.id?' selected':''),transform:'translate('+xy.join(' ')+')','pointer-events':pick?'all':'none',...(pick?{'data-fitting':f.id,tabindex:0,role:'button','aria-label':label}:{})});
      PoolPlan.node(g,'title',{},label+(f.kind==='light'?' · '+PoolDraw.fmt(f.d)+' м от воды':''));
      const mark=PoolPlan.node(g,'g',{transform:f.tangent?'rotate('+Math.atan2(f.tangent[1],f.tangent[0])*180/Math.PI+')':'','class':'fitting-symbol'});
      mark.innerHTML='<circle class="fitting-hit" r="9"/>'+glyphs[f.kind];
    }
  }
  function legend(m){
    return PoolFittings.rows(m).map(f=>'<span><svg viewBox="-10 -10 20 20" aria-hidden="true"><g class="fitting-symbol">'+glyphs[f.kind]+'</g></svg>'+f.label+' · '+f.quantity+'</span>').join('');
  }
  return {draw,legend};
})();

function createEquipmentUI(api){
  const F=PoolFittings,P=PoolState,D=PoolDraw,{ui}=api,el=id=>document.getElementById(id);
  const svg=el('drawing'),settings=el('settings');
  let drag=null,adding='',series='returns',savedFields='';
  const propertyValues=()=>JSON.stringify([...settings.querySelectorAll('#fitting-properties input,#fx-edge')].map(e=>[e.id,e.value]));
  const pending=()=>!!savedFields&&savedFields!==propertyValues();
  const titles={returns:'Форсунки возврата',skimmers:'Скиммеры',drain:'Донные сливы',lights:'Светильники',suction:'Сакшны',ladder:'Навесные лестницы'};
  const notify=t=>{el('alert').hidden=false;el('alert').textContent=t};
  function form({select,field,show}){
    return '<div id="fitting-quantities"></div><div id="fitting-options"></div><div id="fitting-properties"></div>'+
      '<details class="hydro-settings"><summary>Расчёт водообмена</summary>'+select('flowMode','Расчёт расхода')+show('flow-turn',field('turnover','Время полного оборота','ч'))+show('flow-direct',field('flowValue','Расход системы','м³/ч'))+
      show('jets-cap',field('jetFlow','Расход одной форсунки','м³/ч'))+show('skim-params',field('skimFlow','Расход одного скиммера','м³/ч')+select('skimSide','Сторона скиммеров')+
      show('skim-wall','<label class="field">Стена скиммеров<select id="skim-edges" data-key="skimEdge"></select></label>'))+
      '<output id="hydraulic-result" class="hydraulic-result"></output></details>';
  }
  function conditions(s){
    for(const [id,yes] of [['flow-turn',s.flowMode==='turnover'],['flow-direct',s.flowMode==='specified'],['jets-cap',s.type==='overflow'],['skim-params',s.type==='skimmer'],['skim-wall',s.skimSide==='edge']])el(id).hidden=!yes;
  }
  const opts=(arr,selected)=>arr.map(([k,t])=>'<option value="'+k+'"'+(String(k)===String(selected)?' selected':'')+'>'+t+'</option>').join('');
  const wallOpts=(m,selected)=>opts(m.edges.map((e,i)=>[i,'Стена '+(i+1)+' · '+D.fmt(e.len,3)+' м']),selected);
  const number=v=>D.fmt(v,4).replace(/\s/g,'');
  const chosen=m=>m.fittings.items.find(f=>f.id===ui.fittingId);
  function paint(m){
    const s=m.s,h=m.fittings,of=s.type==='overflow',active=chosen(m),fam=s.equipment[s.type];
    if(active)series=active.series;
    if(of&&series==='skimmers')series='returns';
    conditions(s);el('skim-edges').innerHTML=wallOpts(m,s.skimEdge);
    el('hydraulic-result').textContent=D.fmt(m.q.water)+' м³ · '+D.fmt(h.flow)+' м³/ч · оборот '+D.fmt(h.hours)+' ч';
    const kinds=Object.keys(titles).filter(k=>k!=='skimmers'||!of);
    const members=k=>h.items.filter(f=>f.series===k),manual=k=>k==='lights'?s.equipment.lighting.ids!==null:fam[k]!=null;
    el('fitting-quantities').innerHTML=kinds.map(k=>{
      const n=members(k).length,t=titles[k];
      return '<div class="fit-count'+(series===k?' active':'')+'"><button type="button" class="fit-kind" data-series="'+k+'" aria-pressed="'+(series===k)+'">'+t+'</button><div class="fit-stepper">'+
        '<button type="button" data-count-step="-1" data-kind="'+k+'" aria-label="Убрать один · '+t+'"'+(!n?' disabled':'')+'>−</button>'+
        '<input type="text" inputmode="numeric" data-count="'+k+'" aria-label="Количество · '+t+'" value="'+n+'">'+
        '<button type="button" data-count-step="1" data-kind="'+k+'" aria-label="Добавить один · '+t+'"'+(n>=F.limits[k]?' disabled':'')+'>+</button></div></div>';
    }).join('');
    const list=members(series);
    const calculation=series==='returns'?'По водообмену '+h.autoReturns+' шт.':series==='skimmers'?'По водообмену '+h.recommended+' шт.':series==='lights'?'По длине стороны '+D.fmt(h.path.length)+' м — '+h.lightCount+' шт. Шаг до 3 м, центр на 0,6 м ниже воды.':'';
    const mountLabels=[['auto','По типу бассейна · '+(of?'донные':'стеновые')],['floor','Донные'],['wall','Стеновые']];
    const options=(calculation?'<p class="help">'+calculation+(manual(series)?' <button type="button" class="text-btn" id="auto-count">По расчёту</button>':'')+'</p>':'')+
      (series==='returns'?'<label class="field">Размещение форсунок<select id="return-mount">'+opts(mountLabels,fam.mount)+'</select></label>':'')+
      (series==='lights'?'<label class="field">Сторона освещения<select id="light-edge">'+opts([['','Автоматически · длинная сторона']],s.equipment.lighting.edge??'')+wallOpts(m,s.equipment.lighting.edge??'')+'</select></label>':'')+
      '<div class="fit-select-line"><label class="field">Элемент на плане<select id="fitting-list">'+opts([['','Выберите элемент'],...list.map((f,i)=>[f.id,(i+1)+'. '+F.catalog[f.kind].name])],active?.id||'')+'</select></label><button type="button" class="light" id="fitting-add" title="Добавить в указанном месте" aria-label="Поставить ещё один элемент на плане">Поставить на плане</button></div>';
    el('fitting-options').innerHTML=options;
    const props=el('fitting-properties');
    if(!active){props.replaceChildren();savedFields='';return}
    const input=(key,label,value)=>'<label class="field">'+label+'<input id="fx-'+key+'" inputmode="decimal" value="'+number(value)+'"></label>';
    const onWall=F.catalog[active.kind].mount==='wall';
    props.innerHTML=(active.series==='returns'?'<label class="field">Эта форсунка<select id="fx-mount">'+opts([['floor','На дне'],['wall','В стене']],onWall?'wall':'floor')+'</select></label>':'')+
      (onWall?'<label class="field">Стена<select id="fx-edge">'+wallOpts(m,active.edge)+'</select></label>'+input('along','От начала стены, м',active.along):'<div class="fields">'+input('x','Координата X, м',active.p[0])+input('y','Координата Y, м',active.p[1])+'</div>')+
      (['suction','wallReturn','light'].includes(active.kind)?input('depth','От поверхности воды, м',active.d):'')+
      (active.kind==='ladder'?input('steps','Количество ступеней',active.steps):'')+
      '<div class="equipment-actions"><button type="button" class="light" id="fx-apply">Применить</button><button type="button" class="text-btn" id="fx-revert" hidden>Отменить ввод</button><button type="button" class="text-btn" id="fx-remove">Удалить элемент</button></div>';
    savedFields=propertyValues();
  }
  function edit(fn){
    const m=api.model();if(!m||!api.valid())return false;
    const old=ui.fittingId;
    try{const s=P.duplicate(m.s);fn(s,m);if(api.change(s))return true}catch(e){notify(e.message)}
    ui.fittingId=old;return false;
  }
  function open(){el('group-equipment').open=true}
  function reveal(id){
    const node=el(id),aside=node.closest('.inspector');
    if(aside&&aside.scrollHeight>aside.clientHeight&&getComputedStyle(aside).overflowY==='auto'){
      aside.scrollTop+=node.getBoundingClientRect().top-aside.getBoundingClientRect().top-50;
    }else node.scrollIntoView({block:'start'});
  }
  function selectFitting(id,show=false){
    ui.fittingId=id;open();paint(api.model());api.status();api.redraw();if(show)reveal('fitting-options');
  }
  function countOf(m,k){return m.fittings.items.filter(f=>f.series===k).length}
  function setCount(k,amount){
    edit((s,m)=>{
      const result=F.setQuantity(s,m,k,amount);
      series=k;const kept=m.fittings.items.filter(f=>f.series===k).slice(0,amount);
      ui.fittingId=result||(kept.some(f=>f.id===ui.fittingId)?ui.fittingId:kept.at(-1)?.id||'');
    });
  }
  function remove(){edit((s,m)=>{
    const f=chosen(m);if(!f)return;
    F.setQuantity(s,m,f.series,countOf(m,f.series)-1,f.id);ui.fittingId='';
  })}
  function place(p){
    edit((s,m)=>{
      const id=F.setQuantity(s,m,adding,countOf(m,adding)+1);
      const kind=adding==='returns'?(F.defaultMount(s)==='floor'?'floorReturn':'wallReturn'):({lights:'light',skimmers:'skimmer'}[adding]||adding);
      F.store(s,{series:adding,id},F.move(m,{kind},p));ui.fittingId=id;
    });
    adding='';api.mode('select');open();paint(api.model());
  }
  function metres(e){
    const p=svg.createSVGPoint();p.x=e.clientX;p.y=e.clientY;const q=p.matrixTransform(svg.getScreenCTM().inverse());
    return api.map().unproject(q.x,q.y);
  }
  function apply(){edit((s,m)=>{
    const f=chosen(m);if(!f)return;let data={};
    const num=id=>{const n=P.parse(el('fx-'+id).value);if(!Number.isFinite(n))throw Error('Введите числовое значение.');return n};
    if(F.catalog[f.kind].mount==='wall'){
      const along=num('along'),edge=Number(el('fx-edge').value),wall=m.edges[edge];
      if(along<0||along>wall.len+.00005)throw Error('Доступное расстояние от начала стены — до '+D.fmt(wall.len,3)+' м.');
      data={edge,along,p:wall.at(PoolContour.atDistance(wall,along))};
    }else data=F.move(m,f,[num('x'),num('y')]);
    if(el('fx-depth'))data.depth=num('depth');if(el('fx-steps'))data.steps=num('steps');F.store(s,f,data);
  })}
  el('fit-tool').onclick=()=>{api.mode('select');open();reveal('fitting-quantities');el('fitting-quantities').querySelector('button').focus({preventScroll:true})};
  function propertyStatus(e){
    if(e.target.closest('#fitting-properties')&&el('fx-revert')){el('fx-revert').hidden=!pending();api.status()}
  }
  settings.addEventListener('input',propertyStatus);
  settings.addEventListener('change',propertyStatus);
  settings.addEventListener('change',e=>{
    const t=e.target;
    if(t.dataset.count){setCount(t.dataset.count,P.parse(t.value));return}
    if(t.id==='fitting-list'){selectFitting(t.value);return}
    if(t.id==='return-mount')edit((s,m)=>{
      const fam=s.equipment[s.type];fam.mount=t.value;
      const mount=F.defaultMount(s);
      for(const f of m.fittings.items.filter(f=>f.series==='returns')){
        const v=fam.moves[f.id];
        if(v&&F.catalog[f.kind].mount!==mount)delete fam.moves[f.id];
        else if(v)delete v.mount;
      }
    });
    if(t.id==='fx-mount')edit((s,m)=>F.changeMount(s,m,chosen(m),t.value));
    if(t.id==='light-edge')edit(s=>{s.equipment.lighting.edge=t.value===''?null:Number(t.value);for(const move of Object.values(s.equipment.lighting.moves)){delete move.edge;delete move.p;delete move.along}});
    if(t.id==='fx-edge'){
      const wall=api.model().edges[Number(t.value)],field=el('fx-along');
      if(P.parse(field.value)>wall.len)field.value=number(wall.len/2);
    }
  });
  settings.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.matches('[data-count],#fitting-properties input')){e.preventDefault();if(e.target.dataset.count)e.target.blur();else apply()}});
  settings.addEventListener('click',e=>{
    const t=e.target;
    if(t.dataset.series){
      series=t.dataset.series;ui.fittingId=api.model().fittings.items.find(f=>f.series===series)?.id||'';paint(api.model());api.redraw();return;
    }
    if(t.dataset.countStep){const k=t.dataset.kind;setCount(k,countOf(api.model(),k)+Number(t.dataset.countStep));return}
    if(t.id==='fitting-add'){adding=series;api.mode('fixtureAdd');el('edit-hint').textContent='Нажмите место для закладной на плане.';svg.scrollIntoView({block:'nearest'})}
    if(t.id==='auto-count')edit(s=>{if(series==='lights')s.equipment.lighting.ids=null;else s.equipment[s.type][series]=null;ui.fittingId=''});
    if(t.id==='fx-remove')remove();
    if(t.id==='fx-apply')apply();
    if(t.id==='fx-revert'){paint(api.model());api.status()}
  });
  svg.addEventListener('click',e=>{
    if(ui.mode==='fixtureAdd'){e.stopImmediatePropagation();place(metres(e));return}
    const hit=e.target.closest('[data-fitting]');if(hit&&ui.mode==='select'&&ui.zoneEdit<0){e.stopImmediatePropagation();selectFitting(hit.dataset.fitting,true)}
  },true);
  svg.addEventListener('pointerdown',e=>{
    const hit=e.target.closest('[data-fitting]');if(!api.valid()||!hit||ui.mode!=='select'||ui.zoneEdit>=0)return;
    e.stopImmediatePropagation();e.preventDefault();ui.fittingId=hit.dataset.fitting;
    drag={f:chosen(api.model()),id:e.pointerId,x:e.clientX,y:e.clientY,moved:false};svg.setPointerCapture(e.pointerId);
  },true);
  svg.addEventListener('pointermove',e=>{
    if(!drag||drag.id!==e.pointerId)return;
    if(!drag.moved&&Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<3)return;
    drag.moved=true;const m=api.model(),at=F.move(m,drag.f,metres(e));drag.at=at;
    const xy=api.map().project(at.p),g=svg.querySelector('[data-fitting="'+drag.f.id+'"]');
    if(g)g.setAttribute('transform','translate('+xy.join(' ')+')');
  },true);
  svg.addEventListener('pointerup',e=>{
    if(!drag||drag.id!==e.pointerId)return;const d=drag;drag=null;e.stopImmediatePropagation();
    if(d.moved)edit(s=>F.store(s,d.f,d.at));selectFitting(d.f.id,!d.moved);
  },true);
  svg.addEventListener('pointercancel',()=>{drag=null;api.redraw()});
  svg.addEventListener('keydown',e=>{const hit=e.target.closest('[data-fitting]');if(!hit)return;
    if(['Enter',' ','Delete','Backspace'].includes(e.key)){e.preventDefault();e.stopImmediatePropagation();selectFitting(hit.dataset.fitting);if(['Delete','Backspace'].includes(e.key))remove()}
  },true);
  return {form,paint,conditions,pending};
}
