(()=>{
  const el=id=>document.getElementById(id),P=PoolState,G=PoolGeometry,D=PoolDraw;
  const query=new URLSearchParams(location.search),demo=query.get('example')==='zones';
  const edition=['3','4','5','6'].includes(query.get('edition'))?query.get('edition'):'2';
  const draftScope=document.body.dataset.draftScope;
  const storageKey=(demo?'aqualine.pool-pilot.example.v'+edition:'aqualine.pool-pilot.v1')+(draftScope?'.'+draftScope:''),schema='aqualine.pool-pilot/6',formats=new Set([1,2,3,4,5,6].map(v=>'aqualine.pool-pilot/'+v));
  const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const display=v=>String(typeof v==='number'?Number(v.toFixed(7)):v).replace('.',','),fmt=D.fmt;
  const viewTitles={plan:'Вид сверху',x:'Продольный разрез А–А',y:'Поперечный разрез Б–Б',orbit:'Аксонометрия чаши'};
  function loadProject(data){
    if(!data||!formats.has(data.format)||!data.project||typeof data.project!=='object'||Array.isArray(data.project))throw Error('Выберите файл проекта .pool.json этого конструктора.');
    const old=Number(data.format.split('/')[1])<5;
    const previous={gW:300,gD:250,gT:120,gBaseT:data.project.gT??120,gSeat:'none',gSeatW:180,gSeatH:120,gSeatDrop:90,gHaunchDrop:250,gIncline:'straight',equipment:{}};
    const s=P.normalize(old?{...previous,...data.project}:data.project);
    if(old)G.migrateOffsets(s,data.project);
    const oldCount=P.parse(data.project.jetCount);
    const legacy=data.format==='aqualine.pool-pilot/1'||data.format==='aqualine.pool-pilot/2';
    if(legacy&&s.type==='overflow'&&Number.isInteger(oldCount)&&oldCount>=0&&oldCount<=100&&oldCount!==7){
      s.equipment.overflow.returns=Array.from({length:2*Math.ceil(oldCount/2)},(_,i)=>i+1);
    }
    if(legacy&&s.zones.length){
      const edges=PoolContour.of(s),frame={edges,pool:[G.positive(PoolContour.sample(edges))]};
      s.zones=s.zones.flatMap(z=>PoolAnchors.migrate(frame,z));
    }
    return old?P.normalize(s):s;
  }
  let state=demo?loadProject(POOL_EXAMPLE):P.normalize(P.defaults),model=null,mesh=null,valid=false,view=query.get('view')==='liner'?'liner':'plan',axis='x',timer=null,xyText='',lastMesh=null,geoMap=null,editor=null,equipment=null;
  el('open-example').hidden=demo;
  let ui={xCut:50,yCut:50,edit:false,showProfiles:true},notice='';
  const past=[],future=[];
  const newRef=()=>({id:crypto.randomUUID(),revision:0});
  let ref=newRef(),baseline=null,current=null,ready=false,restoring=false,rawChanged=false,activeGroup=null,lastGroup=null;
  let draftLabel=demo?'Пример':'Новый проект',recovered=false,draftAvailable=true,unloadWatching=false;
  try{
    const saved=localStorage.getItem(storageKey);
    if(saved){
      const parsed=JSON.parse(saved),savedState=loadProject(parsed);G.build(savedState);state=savedState;recovered=true;
      if(parsed.draft){
        if(typeof parsed.draft.ref?.id==='string'&&Number.isSafeInteger(parsed.draft.ref.revision))ref=parsed.draft.ref;
        baseline=typeof parsed.draft.baseline==='string'?parsed.draft.baseline:null;
        if(baseline&&parsed.format!==schema){
          const previous=loadProject({format:parsed.format,project:JSON.parse(baseline)});G.build(previous);baseline=JSON.stringify(previous);
        }
        draftLabel=parsed.draft.label||'Черновик';
      }else draftLabel='Черновик';
    }
  }catch{notice='Не удалось восстановить черновик этого браузера.'}
  const orbit=createPoolOrbit(el('orbit'));
  function field(key,label,unit='м'){
    return '<label class="field">'+esc(label||P.labels[key])+'<span class="control"><input data-key="'+key+'" inputmode="decimal" autocomplete="off" spellcheck="false" value="'+esc(display(state[key]))+'"><em>'+unit+'</em></span></label>';
  }
  function select(key,label){return '<label class="field">'+label+'<select data-key="'+key+'">'+Object.entries(P.choices[key]).map(([v,n])=>'<option value="'+v+'"'+(state[key]===v?' selected':'')+'>'+n+'</option>').join('')+'</select></label>'}
  const row=(s,cls='')=>'<div class="fields '+cls+'">'+s+'</div>';
  const show=(id,s)=>'<div id="'+id+'" class="group-body" style="padding:0">'+s+'</div>';
  const group=(id,title,content)=>'<details class="group" id="group-'+id+'"'+(id==='bowl'?' open':'')+'><summary><span>'+title+'<small id="summary-'+id+'"></small></span></summary><div class="group-body">'+content+'</div></details>';
  function coordText(points){return points.map(p=>p.map(display).join('   ')).join('\n')}
  function readPoints(t){
    return t.trim().split(/\n+/).map(line=>line.trim().split(/[;\s]+/).filter(Boolean).map(P.parse));
  }
  function stairsTable(){
    return '<div class="step-count"><span>Ступеней <strong>'+state.steps.length+'</strong></span><div><button class="light" type="button" id="less" aria-label="Убрать последнюю ступень" '+(state.steps.length<=1?'disabled':'')+'>−</button><button class="light" type="button" id="more" aria-label="Добавить ступень" '+(state.steps.length>=24?'disabled':'')+'>+</button></div></div>'+
      '<table class="step-table"><thead><tr><th>№</th><th>Высота, мм</th><th>Проступь, мм</th></tr></thead><tbody>'+state.steps.map((v,i)=>'<tr><td>'+(i+1)+'</td>'+['h','t'].map((k,j)=>'<td><input data-step="'+i+'" data-part="'+k+'" inputmode="decimal" aria-label="'+(j?'Проступь':'Высота')+' ступени '+(i+1)+'" value="'+esc(display(v[k]))+'"></td>').join('')+'</tr>').join('')+'</tbody></table><button type="button" class="light" id="repeat-step">Размер первой — для всех ступеней</button>';
  }
  function setup(){
    const opened=[...el('settings').querySelectorAll('details.group[open]')].map(n=>n.id),restore=!!el('settings').children.length;
    xyText=coordText(state.points);el('project-name').value=state.name;
    el('settings').innerHTML=[
      group('bowl','Чаша и контур',row(select('shape','Форма')+select('type','Водообмен'),'full')+
        show('size-block','<div class="fields"><div id="size-l">'+field('L','Длина')+'</div><div id="size-w">'+field('W','Ширина')+'</div></div>')+
        show('notch-block',row(field('notchL','Вырез по длине')+field('notchW','Вырез по ширине')))+
        '<button type="button" class="light" id="convert-contour">Править контур на плане</button><p class="help">Нажмите длину стены, чтобы изменить размер или задать дугу. При перетаскивании точки Shift фиксирует направление, Alt временно отключает привязки.</p>'+
        show('custom-block','<details class="coords"><summary>Координаты вершин</summary><label class="field">X и Y в метрах, по одной точке на строку<textarea class="points" rows="5" id="points" spellcheck="false">'+esc(xyText)+'</textarea></label></details>')+
        row(field('wall','Стены','мм')+field('slab','Плита дна','мм'))+show('free-block',field('free','Борт над водой','мм'))),
      group('floor','Профиль дна',select('floor','Тип дна')+'<div class="fields"><div id="depth-one">'+field('d1','Глубина')+'</div><div id="depth-two">'+field('d2','Справа')+'</div></div>'+show('split-block',field('split','Граница от левого края'))+'<p class="help">Отсчёт глубин от уровня воды. Направление профиля — слева направо на плане.</p>'),
      group('zones','Зоны глубины','<div id="zone-list"></div><button type="button" class="light" id="new-zone">Обвести зону на плане</button><p class="help">У каждой зоны своя глубина. На границе можно сделать уступ или несколько ступеней.</p>'),
      group('channel','Переливной жёлоб','<svg id="profile" class="profile" role="img" aria-label="Сечение переливного жёлоба"></svg><button type="button" class="light" id="open-profile">Открыть профиль жёлоба</button><p class="help">Жёлоб проходит по наружному контуру стены чаши.</p>'),
      group('stair','Римская лестница',select('stair','Форма лестницы')+show('stair-block',row(select('side','Привязка')+field('stairAlong','До оси от начала борта'))+show('stair-width',field('stairW','Ширина марша'))+'<div id="steps"></div><p class="help">Ступени идут от воды вниз. Первая высота задаёт заглубление верхней проступи. Для круглых ступеней проступь измеряется по радиусу.</p>')),
      group('pit','Техническое помещение',select('room','Техническое помещение')+show('pit-block',select('roomSide','Сторона примыкания')+
        show('room-edge-block','<label class="field">Стена на плане<select data-key="roomEdge" id="room-edges"></select></label>')+field('roomAlong','От начала стены до помещения')+
        row(field('roomL','Длина вдоль стены')+field('roomW','Внутренняя ширина'))+field('roomH','Высота от пола до перекрытия')+
        row(field('roomWall','Новые стены','мм')+field('roomSlab','Плита пола','мм'))+
        row(field('roomRoof','Перекрытие','мм')+field('roomDrop','Верх ниже борта','мм'))+
        '<p class="help">Размеры внутри помещения измеряются между готовыми поверхностями. Отметка верха отсчитывается от борта. Под переливным жёлобом предусмотрена местная выемка.</p>'+
        show('hatch-config',select('hatch','Люк в перекрытии')+show('hatch-size',row(field('hatchL','Длина проёма','мм')+field('hatchW','Ширина проёма','мм'))+row(field('hatchOffsetAlong','От торца до края люка')+field('hatchOffsetAcross','От стены чаши до края люка'))))+
        select('sump','Дренаж в полу помещения')+show('sump-config',
          row(field('sumpL','Длина внутри')+field('sumpW','Ширина внутри'))+field('sumpDepth','Глубина от пола помещения')+
          row(field('sumpWall','Стенки приямка','мм')+field('sumpSlab','Дно приямка','мм'))+
          row(field('sumpAlong','От торца помещения')+field('sumpAcross','От стены чаши'))+
          '<p class="help">Оба отступа измеряются до наружной грани приямка.</p>'))+
        show('legacy-block','<p class="help" id="legacy-label"></p><button class="light" type="button" id="forget-pit">Убрать прежний объект</button>')),
      group('equipment','Водообмен и закладные',equipment.form({select,field,row,show})),
      group('finish','Отделка чаши',select('liningMaterial','Материал отделки')+select('finish','Текстура на чертеже'))
    ].join('');
    el('steps').innerHTML=stairsTable();conditions();if(restore)for(const d of el('settings').querySelectorAll('details.group'))d.open=opened.includes(d.id);
  }
  function visible(id,allowed){el(id).hidden=!allowed}
  function firstLabel(id,text){const lab=el(id).querySelector('label');lab.firstChild.nodeValue=text}
  function conditions(){
    const s=state;
    visible('size-block',s.shape!=='custom');visible('size-w',s.shape!=='circle');visible('custom-block',s.shape==='custom');visible('notch-block',s.shape==='notch');visible('free-block',s.type==='skimmer');firstLabel('size-l',s.shape==='circle'?'Диаметр':'Длина');
    visible('depth-two',s.floor!=='flat');visible('split-block',s.floor==='levels');firstLabel('depth-one',s.floor==='flat'?'Глубина':'Слева');
    visible('group-channel',s.type==='overflow');
    visible('gutter-metric',s.type==='overflow');visible('gutter-method',s.type==='overflow');
    visible('stair-block',s.stair!=='none');visible('stair-width',s.stair==='rect');visible('pit-block',s.room==='attached');visible('room-edge-block',s.roomSide==='edge');
    visible('legacy-block',s.pit!=='none');el('legacy-label').textContent=P.choices.pit[s.pit];
    visible('sump-config',s.sump==='on');visible('hatch-config',P.parse(s.roomRoof)>0);visible('hatch-size',s.hatch==='on');equipment.conditions(s);
    ui.edit=s.shape==='custom';
  }
  function summaries(m){
    const s=m.s,c=P.choices;
    el('project-client').textContent=s.client?'Клиент · '+s.client:'';
    el('summary-bowl').textContent=c.shape[s.shape]+' · '+fmt(m.b.x1-m.b.x0)+' × '+fmt(m.b.y1-m.b.y0)+' м';
    el('summary-floor').textContent=c.floor[s.floor]+' · '+fmt(s.d1)+(s.floor==='flat'?'':' / '+fmt(s.d2))+' м';
    el('summary-channel').textContent=m.g?fmt(s.gW)+' × '+fmt(s.gD)+' мм · '+c.gIncline[s.gIncline].toLowerCase():'';
    el('summary-stair').textContent=s.stair==='none'?'Без лестницы':c.stair[s.stair]+' · '+s.steps.length+' ступ.';
    el('summary-zones').textContent=m.zones.length?m.zones.map(z=>z.name+' '+fmt(z.depth)+' м').join(' · '):'Основной профиль по всей чаше';
    el('summary-pit').textContent=m.ext?.attached?c.roomSide[s.roomSide]+' · '+fmt(s.roomL)+' × '+fmt(s.roomW)+' м':s.pit!=='none'?c.pit[s.pit]:'Без помещения';
    const edges=el('room-edges');edges.innerHTML=m.edges.map((e,i)=>'<option value="'+i+'">Стена '+(i+1)+' · '+fmt(e.len,3)+' м</option>').join('');edges.value=String(s.roomEdge);
    el('summary-finish').textContent=c.liningMaterial[s.liningMaterial]+' · '+c.finish[s.finish];el('summary-equipment').textContent=fmt(m.fittings.flow)+' м³/ч · позиций на плане '+m.fittings.items.length;equipment.paint(m);
  }
  function rows(m){
    const q=m.q,r=m.ext,g=m.g;
    return [
      ['Площадь зеркала','м²',q.plan],['Периметр зеркала','м',q.per],['Объём воды в чаше','м³',q.water],
      ['Плита дна чаши','м³',q.floorSlab],['Стены чаши над плитой','м³',q.wall],['Вертикальные уступы дна','м³',q.web],
      ...(m.pit?[['Оболочка прежнего углубления в дне','м³',q.pitConcrete]]:[]),
      ...(q.fill>0?[['Монолитная надбетонка по плите','м³',q.fill]]:[]),
      ...(m.steps.length?[['Монолитные ступени лестницы','м³',q.stairV]]:[]),
      ...(g?[['Оболочка жёлоба','м³',g.concrete-g.seatV-g.haunchV],...(g.drop?[['Скос примыкания к стене чаши','м³',g.haunchV]]:[]),...(m.s.gSeat==='on'?[['Опорный выступ под террасу','м³',g.seatV]]:[])]:[]),
      ...(r?.attached?[['Техпомещение · новые стены','м³',r.wallV],['Общая стена · продление в глубину','м³',r.extension],['Техпомещение · плита пола','м³',r.slabV],['Техпомещение · перекрытие','м³',r.roofV],...(r.sump?[['Дренажный приямок · стены','м³',r.sump.wallV],['Дренажный приямок · дно','м³',r.sump.baseV]]:[])]:r?[['Прежний отдельный короб','м³',r.concrete]]:[]),
      ['Бетон всего','м³',q.total],['Дно и проступи по поверхности','м²',q.floors],['Стены, подступенки и вертикальные грани','м²',q.side],['Отделка чаши всего','м²',q.finish],
      ...(g?[['Длина жёлоба по оси камеры','пог. м',q.gLength],['Поверхность внутри жёлоба','м²',q.gFinish],['Вместимость жёлоба до кромки','м³',g.voidV]]:[]),
      ...PoolLinerUI.rows(m),['Расчётный расход водообмена','м³/ч',m.fittings.flow],...PoolFittings.rows(m).map(f=>[f.label,'шт.',f.quantity]),...(r?.hatch?[['Люк техпомещения '+fmt(r.hatch.length*1000)+' × '+fmt(r.hatch.width*1000)+' мм','шт.',1]]:[]),...m.zones.flatMap(z=>[['Зона «'+z.name+'» · площадь в плане','м²',z.area],['Зона «'+z.name+'» · в том числе вода','м³',z.water]])];
  }
  const quantityTable=items=>'<table><thead><tr><th>Позиция</th><th>Количество</th></tr></thead><tbody>'+items.map(([name,u,v])=>'<tr'+(name==='Бетон всего'||name==='Отделка чаши всего'?' class="quantity-total"':'')+'><td>'+esc(name)+'</td><td>'+fmt(v,3)+' '+u+'</td></tr>').join('')+'</tbody></table>';
  function quantities(){
    for(const [id,k] of [['q-water','water'],['q-total','total'],['q-finish','finish'],['q-length','gLength']])el(id).textContent=fmt(model.q[k]);
    const cut=PoolLiner.of(model);
    visible('profile-metric',Boolean(cut));
    if(cut){
      el('q-profile').textContent=fmt(cut.profileLength,3)+' пог. м';
      el('q-profile-parts').textContent='Наружный уголок '+fmt(cut.angle.total,3)+' м · крепёжная полоса '+fmt(cut.strip.total,3)+' м';
    }
    el('quant-table').innerHTML=quantityTable(rows(model));
  }
  function renderView(){
    if(!model)return;
    const film=model.s.liningMaterial==='film',tab=document.querySelector('[data-view="liner"]');
    tab.hidden=!film;if(!film&&view==='liner')view='plan';
    const profilesOnPlan=film&&view==='plan';
    visible('profile-tools',profilesOnPlan);
    el('profile-legend').innerHTML=profilesOnPlan&&ui.showProfiles?PoolLinerUI.profileLegend(PoolLiner.of(model)):'';
    const isLiner=view==='liner';el('liner-panel').hidden=!isLiner;el('paper').hidden=isLiner;
    if(isLiner){
      el('plan-tools').hidden=el('edit-strip').hidden=el('fitting-legend').hidden=el('section-tools').hidden=el('orbit-tools').hidden=true;
      editor?.closeEdge();document.querySelectorAll('[data-view]').forEach(x=>x.setAttribute('aria-pressed',String(x===tab)));
      PoolLinerUI.render(el('liner-panel'),model);return;
    }
    const is3=view==='orbit';el('orbit').hidden=!is3;el('drawing').toggleAttribute('hidden',is3);el('section-tools').hidden=is3;el('orbit-tools').hidden=!is3;
    document.querySelectorAll('[data-view]').forEach(x=>x.setAttribute('aria-pressed',String(x.dataset.view===view)));
    el('view-name').textContent=viewTitles[view];el('view-units').textContent=is3?'Ортогональный вид':'Размеры в мм';el('drawing').setAttribute('aria-label',viewTitles[view]);
    el('drawing').dataset.edit=String(view==='plan'&&model.s.shape==='custom');el('center-sump').hidden=!model.ext?.sump;el('center-pit').hidden=!model.ext&&!model.pit;el('center-pit').textContent=model.ext?.hatch?'Через люк':model.ext?.attached?'Через помещение':'Через прежний объект';
    el('plan-tools').hidden=view!=='plan';el('fitting-legend').hidden=view!=='plan';el('fitting-legend').innerHTML=view==='plan'?PoolEquipmentPlan.legend(model):'';if(view!=='plan'){el('edit-strip').hidden=true;editor?.closeEdge()}else editor?.tools();
    el('roof-control').hidden=!model.ext?.roof;el('hatch-control').hidden=!model.ext?.hatch||!el('roof-layer').checked;
    const use=(view==='x'||view==='y')?view:axis;
    const cb=D.cutBounds(model),pct=use==='x'?'yCut':'xCut',extent=use==='x'?cb.y1-cb.y0:cb.x1-cb.x0,offset=use==='x'?cb.y0-model.b.y0:cb.x0-model.b.x0;
    el('cut-title').textContent=use==='x'?'А–А по ширине':'Б–Б по длине';el('cut-value').textContent=fmt(offset+extent*ui[pct]/100,3)+' м';
    el('cut').value=ui[pct];el('switch-cut').hidden=view!=='plan';el('switch-cut').textContent=use==='x'?'Линия Б–Б':'Линия А–А';
    if(is3){if(lastMesh!==mesh){orbit.place(model,mesh);lastMesh=mesh}orbit.request()}else{geoMap=D.render(el('drawing'),model,mesh,view,ui);if(view==='plan')editor?.positionEdge()}
  }
  function pendingEdit(){return !!editor?.pending()||!!equipment?.pending()}
  function dirty(){return ready&&(rawChanged||current!==baseline||pendingEdit())}
  function warnOnExit(event){event.preventDefault();event.returnValue=''}
  function status(){
    const unsaved=dirty();
    if(unsaved!==unloadWatching){
      if(unsaved)window.addEventListener('beforeunload',warnOnExit);else window.removeEventListener('beforeunload',warnOnExit);
      unloadWatching=unsaved;
    }
    const label=el('save-state');label.dataset.dirty=String(unsaved);
    label.textContent=pendingEdit()?'Есть незавершённая правка':rawChanged&&!valid?'Есть несохранённые изменения · проверьте параметры':unsaved?'Есть несохранённые изменения':ref.revision?'Сохранено в сервисе':draftLabel;
    label.title=unsaved?(draftAvailable?'Последний корректный чертёж хранится в черновике этого браузера.':'Сохраните проект в сервисе или в JSON.'):'';
    el('undo-plan').disabled=!past.length&&!(rawChanged&&!valid);
    el('redo-plan').disabled=!future.length||rawChanged;
    el('service-save').disabled=!valid||pendingEdit();
  }
  function stash(){
    try{
      localStorage.setItem(storageKey,JSON.stringify({format:schema,project:model.s,draft:{ref,baseline,label:draftLabel}}));draftAvailable=true;
    }catch{draftAvailable=false}
  }
  function remember(clean,group){
    const value=JSON.stringify(clean);
    if(ready&&!restoring&&current!==null&&current!==value){
      if(!group||group!==lastGroup){past.push(current);if(past.length>60)past.shift()}
      future.length=0;lastGroup=group;
    }
    current=value;rawChanged=false;
  }
  function compute(save=true,prepared=null,group=activeGroup){
    clearTimeout(timer);
    try{
      const clean=prepared?.clean||P.normalize(state);
      if(!prepared&&model)PoolAnchors.reanchor(clean,model);
      const next=prepared?.next||G.build(clean),scene=prepared?.scene||PoolMesh.make(next);
      state.zones=P.duplicate(clean.zones);state.equipment=P.duplicate(clean.equipment);state.skimEdge=clean.skimEdge;state.roomEdge=clean.roomEdge;
      model=next;mesh=scene;valid=true;
      remember(clean,group);if(ready&&save)stash();
      el('alert').hidden=true;el('drawing-note').hidden=true;
      el('notes').hidden=!model.notes.length;el('notes').textContent=model.notes.join(' ');
      summaries(model);quantities();editor?.sync(model);D.profile(el('profile'),model.g);renderView();
    }catch(e){
      valid=false;el('alert').hidden=false;el('alert').textContent=e.message;el('notes').hidden=true;
      el('drawing-note').hidden=false;el('drawing-note').textContent=model?'Показан последний корректный чертёж':'Проверьте параметры проекта';
      if(ready)rawChanged=true;
    }
    for(const id of ['csv','print','save','service-save','to-service','create-estimate'])if(el(id))el(id).disabled=!valid;
    status();return valid;
  }
  function commit(candidate,reanchor=true){
    activeGroup=null;
    const clean=P.normalize(candidate);if(reanchor)PoolAnchors.reanchor(clean,model);
    const next=G.build(clean),scene=PoolMesh.make(next);
    state=P.duplicate(clean);setup();compute(true,{clean,next,scene});
  }
  function schedule(){clearTimeout(timer);rawChanged=true;valid=false;status();for(const id of ['csv','print','save','service-save','to-service','create-estimate'])if(el(id))el(id).disabled=true;timer=setTimeout(()=>compute(),100)}
  function readControls(e){
    const input=e.target,k=input.dataset.key;
    if(!k&&input.dataset.step===undefined&&input.id!=='points')return;
    if(input.tagName==='SELECT')activeGroup=null;
    else if(activeGroup?.field!==input)activeGroup={field:input};
    if(k){
      if(k==='shape'&&input.value==='custom'&&model&&model.s.shape!=='custom'){editor.asCustom();return}
      if(k==='room'&&input.value==='attached'&&state.pit==='outside'){el('alert').hidden=false;el('alert').textContent='Уберите прежний отдельный короб, затем пристройте техпомещение.';input.value=state.room;return}
      editor.closeEdge();state[k]=input.value;
      if(k==='shape')editor.reset();
      if(input.tagName==='SELECT'){conditions();compute();return}
    }else if(input.dataset.step!==undefined){editor.closeEdge();state.steps[Number(input.dataset.step)][input.dataset.part]=input.value}
    else if(input.id==='points'){editor.closeEdge();xyText=input.value;state.points=readPoints(xyText);state.bulges=state.points.map((_,i)=>state.bulges[i]||0)}
    else return;
    if(e.type==='change'){compute();activeGroup=null}else schedule();
  }
  el('settings').addEventListener('input',e=>{if(e.target.tagName!=='SELECT')readControls(e)});
  el('settings').addEventListener('change',readControls);
  el('liner-panel').addEventListener('change',e=>{
    if(!e.target.dataset.liner)return;
    const next=P.duplicate(state);next[e.target.dataset.liner]=e.target.value;
    try{commit(next,false)}catch(err){const msg=el('liner-error');msg.textContent=err.message;msg.hidden=false;e.target.value=display(state[e.target.dataset.liner]);e.target.focus()}
  });
  el('settings').addEventListener('click',e=>{
    const id=e.target.id;
    if(id==='new-zone'){editor.startZone();return}if(id==='open-profile'||id==='profile'){editor.openProfile();return}
    if(id==='convert-contour'){editor.asCustom();return}if(id==='forget-pit'){const next=P.duplicate(state);next.pit='none';try{commit(next);editor.closeEdge()}catch(err){el('alert').hidden=false;el('alert').textContent=err.message}return}
    if(!['less','more','repeat-step'].includes(id))return;
    editor.closeEdge();if(id==='less'&&state.steps.length>1)state.steps.pop();
    if(id==='more'&&state.steps.length<24)state.steps.push({...state.steps.at(-1)});
    if(id==='repeat-step')state.steps=state.steps.map(()=>({...state.steps[0]}));
    el('steps').innerHTML=stairsTable();compute();
  });
  el('project-name').addEventListener('input',e=>{editor.closeEdge();if(activeGroup?.field!==e.target)activeGroup={field:e.target};state.name=e.target.value;schedule()});
  document.addEventListener('focusout',e=>{if(activeGroup?.field===e.target){if(rawChanged)compute();activeGroup=null}});
  function travel(back){
    if(rawChanged)compute();
    if(!valid&&rawChanged){activeGroup=null;commit(JSON.parse(current),false);return}
    const from=back?past:future,to=back?future:past;if(!from.length)return;
    const target=from.at(-1),old=current;
    restoring=true;
    try{editor.reset();ui.fittingId='';commit(JSON.parse(target),false);from.pop();to.push(old);lastGroup=null}
    finally{restoring=false;status()}
  }
  el('undo-plan').onclick=()=>travel(true);el('redo-plan').onclick=()=>travel(false);
  document.addEventListener('keydown',e=>{
    if(!(e.ctrlKey||e.metaKey)||e.altKey||e.defaultPrevented||document.querySelector('dialog[open]'))return;
    if(e.target.closest?.('input,textarea,select,[contenteditable=true]'))return;
    const code=e.code;
    if(code==='KeyZ'||code==='KeyY'){e.preventDefault();travel(code==='KeyZ'&&!e.shiftKey)}
  });
  document.querySelectorAll('[data-view]').forEach(btn=>btn.addEventListener('click',()=>{view=btn.dataset.view;if(view==='x'||view==='y')axis=view;renderView()}));
  el('switch-cut').addEventListener('click',()=>{axis=axis==='x'?'y':'x';renderView()});
  el('cut').addEventListener('input',e=>{const a=view==='plan'?axis:view;ui[a==='x'?'yCut':'xCut']=Number(e.target.value);renderView()});
  function throughRoom(sump){
    if(!model)return;
    const bounds=D.cutBounds(model),pb=G.bounds(model.ext?model.ext.ip:model.pit.r);
    const center=(sump?model.ext.sump.center:model.ext?.hatch?.center)||(model.ext?.attached?model.ext.center:[(pb.x0+pb.x1)/2,(pb.y0+pb.y1)/2]);
    if(model.ext?.attached){const a=model.ext.shared[0],b=model.ext.shared.at(-1);axis=Math.abs(b[0]-a[0])>Math.abs(b[1]-a[1])?'y':'x';view=axis}
    else if(view==='plan')axis='x';
    if(axis==='x')ui.yCut=Math.min(99.9,Math.max(.1,100*(center[1]-bounds.y0)/(bounds.y1-bounds.y0)));
    else ui.xCut=Math.min(99.9,Math.max(.1,100*(center[0]-bounds.x0)/(bounds.x1-bounds.x0)));
    renderView();
  }
  el('center-pit').onclick=()=>throughRoom(false);el('center-sump').onclick=()=>throughRoom(true);
  el('top-view').onclick=()=>orbit.top();el('bottom-view').onclick=()=>orbit.bottom();
  el('home-view').addEventListener('click',()=>orbit.reset());el('water').addEventListener('change',e=>orbit.setWater(e.target.checked));
  el('show-profiles').addEventListener('change',e=>{ui.showProfiles=e.target.checked;renderView()});
  el('roof-layer').onchange=e=>{orbit.setRoof(e.target.checked);el('hatch-control').hidden=!model?.ext?.hatch||!e.target.checked};
  el('hatch-open').onchange=e=>orbit.setHatch(e.target.checked);
  function download(name,body,type){
    const url=URL.createObjectURL(new Blob([body],{type})),a=document.createElement('a');a.href=url;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),2000);
  }
  const fileStem=()=>model.s.name.replace(/[\\/:*?"<>|\u0000-\u001f]/g,'-').trim().slice(0,90)||'Бассейн';
  const preparedFile=data=>{const clean=loadProject(data),next=G.build(clean);return {clean,next,scene:PoolMesh.make(next)}};
  const library=createProjectLibrary({
    dirty,pending:pendingEdit,ref:()=>({...ref}),prepare:preparedFile,
    snapshot(){if(rawChanged)compute();return valid?{format:schema,project:JSON.parse(current)}:null},
    blank:()=>({format:schema,project:P.defaults}),
    error(message){el('alert').hidden=false;el('alert').textContent=message},
    open(prepared,record,label){
      restoring=true;
      try{
        editor.reset();ui.fittingId='';activeGroup=lastGroup=null;past.length=future.length=0;
        ref=record||newRef();state=P.duplicate(prepared.clean);draftLabel=label;baseline=label==='Новый проект'?null:JSON.stringify(state);
        setup();compute(true,prepared);el('export-tip').hidden=true;
      }finally{restoring=false;status()}
    },
    saved(record,document,previous){
      if(current===JSON.stringify(previous.project)&&(document.project.name!==model.s.name||document.project.client!==model.s.client))commit(document.project,false);
      ref={id:record.id,revision:record.revision};baseline=JSON.stringify(document.project);draftLabel='Сохранено в сервисе';stash();status();
    }
  });
  el('save').addEventListener('click',()=>{if(compute(false))download(fileStem()+'.pool.json',JSON.stringify({format:schema,project:model.s},null,2),'application/json')});
  el('open').addEventListener('click',()=>el('file').click());
  el('file').addEventListener('change',async e=>{
    const file=e.target.files[0];e.target.value='';if(!file)return;
    try{
      if(file.size>2000000)throw Error('Файл проекта слишком велик.');
      await library.replace(JSON.parse(await file.text()),null,'Открыт из JSON');
    }catch(err){el('alert').hidden=false;el('alert').textContent='Не удалось открыть проект. '+err.message}
  });
  const transfer=el('estimate-transfer');
  if(transfer)el('create-estimate').onclick=()=>{
    if(!compute(false))return;
    transfer.elements.takeoff.value=JSON.stringify(PoolTakeoff.make(model));
    transfer.requestSubmit();
  };
  el('to-service').onclick=()=>{
    if(!compute(false))return;
    download(fileStem()+'.takeoff.json',JSON.stringify(PoolTakeoff.make(model),null,2),'application/json');
    const tip=el('export-tip');tip.hidden=false;tip.textContent='Ведомость скачана. В калькуляторе выберите «Из конструктора» и откройте файл .takeoff.json.';
    if(location.hostname==='127.0.0.1'&&location.port==='56978'){
      const link=document.createElement('a');link.textContent='Открыть локальный калькулятор';link.href='http://127.0.0.1:56979/';link.target='_blank';link.rel='noopener';tip.append(' ',link);
    }
  };
  el('csv').addEventListener('click',()=>{
    if(!compute(false))return;const data=[['Позиция','Количество','Единица'],...rows(model).map(([n,u,v])=>[n,Number(v.toFixed(3)).toString().replace('.',','),u])];
    download(fileStem()+' — объёмы.csv','\ufeff'+data.map(r=>r.map(v=>'"'+v.replace(/"/g,'""')+'"').join(';')).join('\r\n'),'text/csv;charset=utf-8');
  });
  function printSheets(){
    if(!valid||!model)return;
    const safe=esc(model.s.name);
    const s=model.s,r=model.ext,g=model.g;
    const project='<h1>'+safe+'</h1>',desc='<p>'+(s.client?'Клиент · '+esc(s.client)+' · ':'')+'Аквалайн · '+P.choices.type[s.type]+' бассейн · размеры в мм · отметка воды 0,000</p>';
    let detail='';
    const property=(n,value)=>'<tr><td>'+esc(n)+'</td><td>'+esc(value)+'</td></tr>';
    if(g){
      const dims=[['Ширина × глубина камеры',fmt(s.gW)+' × '+fmt(s.gD)+' мм'],['Наружная стенка / дно',fmt(s.gT)+' / '+fmt(s.gBaseT)+' мм'],['Полка от чаши',fmt(s.gNear)+' мм'],['Примыкание к стене чаши',P.choices.gIncline[s.gIncline]]];
      if(g.drop)dims.push(['Скос · вылет × понижение',fmt(g.run*1000)+' × '+fmt(g.drop*1000)+' мм']);
      if(s.channel==='trap')dims.push(['Ширина снизу / смещение дна',fmt(s.gBottom)+' / '+fmt((s.gW-s.gBottom)*s.gBottomPos/100)+' мм']);
      if(s.channel==='slot')dims.push(['Щель / крышка / положение',fmt(s.slot)+' мм / '+fmt(s.cover)+' мм / '+fmt(s.gSlotPos)+'%']);
      if(s.gSeat==='on')dims.push(['Полка × высота торца',fmt(s.gSeatW)+' × '+fmt(s.gSeatH)+' мм'],['Опорная полка ниже борта',fmt(s.gSeatDrop)+' мм']);
      detail='<div class="sheet">'+project+desc+'<h2>Профиль переливного жёлоба</h2><div class="print-profile"><svg id="print-profile"></svg><div><h3>'+P.choices.channel[s.channel]+'</h3><table>'+dims.map(d=>property(...d)).join('')+'</table>'+
        (r?.attached?'<h3>Техническое помещение</h3><table>'+property('Длина вдоль стены × ширина',fmt(s.roomL)+' × '+fmt(s.roomW)+' м')+property('Внутренняя высота',fmt(s.roomH)+' м')+property('Стены / пол / перекрытие',fmt(s.roomWall)+' / '+fmt(s.roomSlab)+' / '+fmt(s.roomRoof)+' мм')+(r.hatch?property('Проём люка',fmt(s.hatchL)+' × '+fmt(s.hatchW)+' мм'):'')+(r.sump?property('Дренажный приямок · длина × ширина × глубина',fmt(s.sumpL)+' × '+fmt(s.sumpW)+' × '+fmt(s.sumpDepth)+' м'):'')+'</table>':'')+'</div></div></div>';
    }
    const positions=rows(model),pageSize=Math.ceil(positions.length/Math.ceil(positions.length/56)),quantityPages=[];
    for(let i=0;i<positions.length;i+=pageSize){
      const page=positions.slice(i,i+pageSize),mid=Math.ceil(page.length/2);
      const tables=page.length<=28?quantityTable(page):'<div class="quantity-columns">'+quantityTable(page.slice(0,mid))+quantityTable(page.slice(mid))+'</div>';
      quantityPages.push('<div class="sheet quantity-sheet"><h1>'+safe+' · ведомость объёмов</h1>'+tables+'<p>'+(s.liningMaterial==='film'?'Расход плёнки учитывает раскрой. ':'')+'Толщина плиты измерена по вертикали. Глубины заданы от уровня воды.</p></div>');
    }
    const profileLegend=ui.showProfiles?PoolLinerUI.profileLegend(PoolLiner.of(model)):'';
    el('printout').innerHTML='<div class="sheet">'+project+desc+'<div class="print-grid"><div><h2>План чаши</h2><svg id="print-plan" class="drawing"></svg><div class="profile-legend">'+profileLegend+'</div><div class="fitting-legend">'+PoolEquipmentPlan.legend(model)+'</div></div><div><h2>Разрез А–А</h2><svg id="print-x" class="drawing"></svg><h2>Разрез Б–Б</h2><svg id="print-y" class="drawing"></svg></div></div></div>'+detail+quantityPages.join('')+PoolLinerUI.print(model,safe);
    if(g)editor.drawProfile(el('print-profile'),s,g);
    for(const v of ['plan','x','y'])D.render(el('print-'+v),model,mesh,v,{...ui,edit:false},v==='plan'?{w:560,h:380}:{w:480,h:195});
  }
  window.addEventListener('beforeprint',printSheets);el('print').addEventListener('click',()=>{if(compute(false)){printSheets();window.print()}});
  editor=createPoolEditor({ui,model:()=>model,map:()=>geoMap,commit,status,escape:esc,isPlan:()=>view==='plan',plan:()=>{view='plan';renderView()},redraw:renderView});
  equipment=createEquipmentUI({ui,status,model:()=>model,map:()=>geoMap,valid:()=>valid,change:s=>editor.change(s),mode:(...args)=>editor.mode(...args),redraw:renderView});
  setup();if(!compute(false)&&state.name!==P.defaults.name){state=P.duplicate(P.defaults);setup();compute(false)}
  if(!recovered)baseline=current;ready=true;status();
  if(notice)el('save-state').textContent=notice;
  let lastWidth=0,resizeFrame=0;
  if(window.ResizeObserver)new ResizeObserver(([entry])=>{
    const width=entry.contentRect.width;
    if(Math.abs(width-lastWidth)<=.5)return;
    lastWidth=width;
    if(!resizeFrame)resizeFrame=requestAnimationFrame(()=>{resizeFrame=0;renderView()});
  }).observe(el('paper'));
  else window.addEventListener('resize',renderView);
})();
