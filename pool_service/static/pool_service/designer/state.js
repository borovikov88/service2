const PoolState=(()=>{
  const defaults={name:'Бетонный бассейн',client:'',shape:'rect',L:6,W:3.5,notchL:1.6,notchW:1.2,points:[[0,0],[6,0],[6,2.1],[4.3,2.1],[4.3,3.5],[0,3.5]],type:'overflow',free:120,wall:200,slab:200,floor:'flat',d1:1.5,d2:1.85,split:3,
    channel:'rect',gW:200,gD:200,gT:200,gBottom:160,slot:45,cover:75,pit:'none',pL:.65,pW:.55,pD:.45,pX:3,pY:1.75,pGap:.30,stair:'none',side:'left',stairAlong:1.75,stairW:1.7,steps:Array.from({length:5},()=>({h:240,t:300})),finish:'mosaic'};
  Object.assign(defaults,{bulges:[],zones:[],room:'none',roomSide:'right',roomEdge:0,roomAlong:0,roomL:2,roomW:2,roomH:2,roomWall:180,roomSlab:200,roomRoof:180,roomDrop:0,gBaseT:200,gBottomPos:50,gNear:0,gHaunchRun:0,gHaunchDrop:350,gIncline:'sloped',gSlotPos:50,gSeat:'on',gSeatW:150,gSeatH:150,gSeatDrop:250});
  Object.assign(defaults,{liningMaterial:'film',flowMode:'turnover',turnover:6,flowValue:12,jetFlow:3.5,skimFlow:7,skimSide:'left',skimEdge:0,
    equipment:{overflow:{},skimmer:{},lighting:{ids:null,edge:null,moves:{}},extra:[{id:'m-drain-default',kind:'drain'}]},
    hatch:'on',hatchL:700,hatchW:700,hatchOffsetAlong:.65,hatchOffsetAcross:.9,
    sump:'none',sumpL:.5,sumpW:.5,sumpDepth:.5,sumpWall:150,sumpSlab:150,sumpAlong:.10,sumpAcross:.10});
  Object.assign(defaults,{linerWidth:'1.65',linerGripWidth:'1.65',linerWallMode:'auto',linerRollLength:25,linerGripLength:25});
  const choices={shape:{rect:'Прямоугольник',circle:'Круг',ell:'Овал',notch:'Г-образная',custom:'Свой контур'},type:{overflow:'Переливной',skimmer:'Скиммерный'},floor:{flat:'Ровное дно',slope:'Плавный уклон',levels:'Два уровня с уступом'},channel:{rect:'Прямоугольный',trap:'Трапециевидный',arc:'Дуговой',slot:'Щелевой'},pit:{none:'Без прежнего объекта',inside:'Углубление дна старого проекта',outside:'Отдельный короб старого проекта'},room:{none:'Без помещения',attached:'Пристроить к чаше'},roomSide:{right:'Справа',left:'Слева',top:'Сверху на плане',bottom:'Снизу на плане',edge:'По номеру стены'},gIncline:{straight:'Под прямым углом',sloped:'Со скосом к стене'},gSeat:{none:'Без выступа',on:'С опорным выступом'},stair:{none:'Без лестницы',rect:'Прямоугольная',half:'Полукруглая',round:'Круглая',corner:'Угловая'},side:{left:'Левый торец',right:'Правый торец',top:'Верхний борт',bottom:'Нижний борт'},finish:{mosaic:'Голубая мозаика',graphite:'Графит',sand:'Песочная'}};
  Object.assign(choices,{liningMaterial:{film:'Плёнка ПВХ',mosaic:'Мозаика',tile:'Плитка'},flowMode:{turnover:'По времени оборота',specified:'Задать расход'},skimSide:{left:'Слева',right:'Справа',top:'Сверху на плане',bottom:'Снизу на плане',edge:'По номеру стены'},sump:{none:'Без приямка',on:'Приямок для дренажного насоса'},hatch:{on:'С люком',none:'Без люка'}});
  const rollWidths={'1.65':'1,65 м','1.8':'1,80 м','2.05':'2,05 м'};
  Object.assign(choices,{linerWidth:rollWidths,linerGripWidth:rollWidths,linerWallMode:{auto:'Автоматически',horizontal:'Горизонтально',vertical:'Вертикально'}});
  const labels={L:'Длина',W:'Ширина',notchL:'Длина выреза',notchW:'Ширина выреза',free:'Борт над водой',wall:'Толщина стен',slab:'Толщина плиты',d1:'Глубина слева',d2:'Глубина справа',split:'Граница от левого края',gW:'Ширина камеры',gD:'Глубина жёлоба',gT:'Толщина оболочки жёлоба',gBottom:'Ширина дна жёлоба',slot:'Ширина щели',cover:'Толщина перекрытия',pL:'Длина приямка',pW:'Ширина приямка',pD:'Глубина приямка',pX:'Центр X',pY:'Центр Y',pGap:'Зазор от конструкции',stairAlong:'Положение лестницы вдоль борта',stairW:'Ширина лестницы'};
  const parse=v=>typeof v==='number'?v:(typeof v==='string'&&/^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)$/.test(v.trim())?Number(v.trim().replace(',','.')):NaN);
  Object.assign(labels,{turnover:'Время полного оборота',flowValue:'Расход системы',jetFlow:'Расход одной форсунки',skimFlow:'Расход одного скиммера',skimEdge:'Стена скиммеров',hatchL:'Длина проёма',hatchW:'Ширина проёма',hatchOffsetAlong:'От торца до края люка',hatchOffsetAcross:'От стены чаши до края люка',sumpL:'Длина приямка',sumpW:'Ширина приямка',sumpDepth:'Глубина приямка',sumpWall:'Толщина стен приямка',sumpSlab:'Дно приямка',sumpAlong:'Приямок от торца',sumpAcross:'Приямок от стены чаши',roomEdge:'Стена помещения',roomAlong:'От начала стены до помещения',roomL:'Вдоль стены',roomW:'Вылет помещения',roomH:'Высота в свету',roomWall:'Стены помещения',roomSlab:'Плита помещения',roomRoof:'Перекрытие помещения',roomDrop:'Дополнительное заглубление',gBaseT:'Толщина дна жёлоба',gBottomPos:'Смещение дна трапеции',gNear:'Полка у чаши',gHaunchRun:'Вылет скоса от стены',gHaunchDrop:'Понижение скоса у стены',gSlotPos:'Положение щели',gSeatW:'Вылет опоры',gSeatH:'Высота опоры',gSeatDrop:'Отметка верха опоры'});
  const duplicate=o=>JSON.parse(JSON.stringify(o));
  function normalize(input){
    const s=duplicate(defaults);
    for(const k of Object.keys(s))if(Object.hasOwn(input,k))s[k]=input[k];
    if(!Object.hasOwn(input,'gBaseT')&&Object.hasOwn(input,'gT'))s.gBaseT=input.gT;
    if(s.gSeat==='on')s.gSeatH=parse(s.gD)+parse(s.gBaseT)-parse(s.gSeatDrop);
    for(const [k,allowed] of Object.entries(choices))if(!Object.hasOwn(allowed,s[k]))throw Error('Неизвестный вариант параметра «'+k+'».');
    s.linerWidth=String(s.linerWidth);s.linerGripWidth=String(s.linerGripWidth);
    if(typeof s.client!=='string'||s.client.trim().length>255)throw Error('Введите имя клиента длиной до 255 символов.');
    s.client=s.client.trim();
    s.name=String(s.name||'Бетонный бассейн').slice(0,100);
    const on=new Set(['wall','slab','d1','jetFlow','skimFlow',s.flowMode==='specified'?'flowValue':'turnover']);
    if(s.type==='skimmer'&&s.skimSide==='edge')on.add('skimEdge');
    if(s.room==='attached'&&s.hatch==='on'&&parse(s.roomRoof)>0)for(const k of ['hatchL','hatchW','hatchOffsetAlong','hatchOffsetAcross'])on.add(k);
    if(s.shape!=='custom')on.add('L');if(!['circle','custom'].includes(s.shape))on.add('W');
    if(s.shape==='notch'){on.add('notchL');on.add('notchW')}
    if(s.floor!=='flat')on.add('d2');if(s.floor==='levels')on.add('split');
    if(s.type==='skimmer')on.add('free');else{
      ['gW','gD','gT'].forEach(k=>on.add(k));if(s.channel==='trap'){on.add('gBottom');on.add('gBottomPos')}if(s.channel==='slot'){on.add('slot');on.add('cover')}
      ['gBaseT','gNear'].forEach(k=>on.add(k));if(s.gIncline==='sloped'){on.add('gHaunchRun');on.add('gHaunchDrop')};if(s.channel==='slot')on.add('gSlotPos');if(s.gSeat==='on')['gSeatW','gSeatH','gSeatDrop'].forEach(k=>on.add(k));
    }
    if(s.room==='attached')for(const k of ['roomL','roomW','roomH','roomAlong','roomWall','roomSlab','roomRoof','roomDrop','roomEdge'])on.add(k);
    if(s.room==='attached'&&s.sump==='on')for(const k of ['sumpL','sumpW','sumpDepth','sumpWall','sumpSlab','sumpAlong','sumpAcross'])on.add(k);
    if(s.pit!=='none'){['pL','pW','pD','pY'].forEach(k=>on.add(k));on.add(s.pit==='inside'?'pX':'pGap')}
    if(s.stair!=='none'){on.add('stairAlong');if(s.stair==='rect')on.add('stairW')}
    const zero=new Set(['sumpAlong','sumpAcross','skimEdge','hatchOffsetAlong','hatchOffsetAcross','stairAlong','pX','pY','pGap','free','roomAlong','roomEdge','roomRoof','roomDrop','gSeatDrop','gNear','gHaunchRun','gSlotPos','gBottomPos']);
    for(const k of Object.keys(labels)){
      const v=parse(s[k]);
      if(on.has(k)&&(!Number.isFinite(v)||(zero.has(k)?v<0:v<=0)||v>10000))throw Error('Введите корректное число в поле «'+labels[k]+'».');
      s[k]=Number.isFinite(v)?v:defaults[k];
    }
    for(const [k,title] of [['linerRollLength','основной плёнки'],['linerGripLength','противоскользящей плёнки']]){
      const metres=parse(s[k]);
      if(!Number.isFinite(metres)||metres<1||metres>1000)throw Error('Длина рулона '+title+' должна быть от 1 до 1 000 м.');
      s[k]=Math.round(metres*1000)/1000;
    }
    if(s.L>1000||s.W>1000)throw Error('Длина и ширина чаши в пилоте ограничены 1 000 м.');
    if(s.jetFlow<3.5||s.jetFlow>4||s.skimFlow<7||s.skimFlow>8)throw Error('Для форсунки задайте 3,5–4,0 м³/ч, для скиммера 7–8 м³/ч.');
    if(!Number.isInteger(s.skimEdge))throw Error('Проверьте номер стены скиммеров.');
    s.equipment=PoolFittings.normalize(s.equipment);
    if(!Array.isArray(s.steps)||s.steps.length<1||s.steps.length>24)throw Error('Задайте от 1 до 24 ступеней.');
    s.steps=s.steps.map((t,i)=>{
      const h=parse(t.h),d=parse(t.t);
      if(s.stair!=='none'&&(!Number.isFinite(h)||!Number.isFinite(d)||h<=0||d<=0||h>10000||d>10000))throw Error('Проверьте высоту и проступь ступени '+(i+1)+'.');
      return {h:Number.isFinite(h)?h:240,t:Number.isFinite(d)?d:300};
    });
    if(!Array.isArray(s.points)||s.points.length>100)throw Error('Проверьте вершины собственного контура.');
    s.points=s.points.map(p=>Array.isArray(p)?p.map(parse):[]);
    if(!Array.isArray(s.bulges))throw Error('Проверьте параметры дуг.');
    s.bulges=s.points.map((_,i)=>parse(s.bulges[i]??0));
    if(s.bulges.some(v=>!Number.isFinite(v)||Math.abs(v)>25))throw Error('Проверьте стрелу дуги. Для полной окружности используйте форму «Круг».');
    if(s.gSlotPos>100||s.gBottomPos>100||!Number.isInteger(s.roomEdge))throw Error('Проверьте номер стены и положение в процентах.');
    if(!Array.isArray(s.zones)||s.zones.length>24)throw Error('В проекте можно задать до 24 зон дна.');
    s.zones=s.zones.map((zone,i)=>{
      if(!zone||!Array.isArray(zone.points)||zone.points.length<3||zone.points.length>2000)throw Error('Зоне '+(i+1)+' нужен замкнутый контур из 3–2000 точек.');
      const construction=zone.construction||'profile';if(!['profile','fill'].includes(construction))throw Error('Неизвестная конструкция зоны.');
      const anchors=Array.isArray(zone.anchors)?zone.anchors.map(a=>a&&Number.isInteger(a.edge)&&a.edge>=0&&Number.isFinite(a.t)&&a.t>=0&&a.t<=1?{edge:a.edge,t:a.t}:null):[];
      const depth=parse(zone.depth),n=parse(zone.n??2),run=parse(zone.run??280),transition=zone.transition||'drop';
      if(!Number.isFinite(depth)||depth<=0||depth>100||!['steps','drop'].includes(transition)||!Number.isInteger(n)||n<1||n>16||!(run>0&&run<=10000))throw Error('Проверьте глубину и ступени зоны '+(i+1)+'.');
      return {construction,anchors,name:String(zone.name||'Зона '+(i+1)).slice(0,50),depth,transition,n,run,points:zone.points.map(pt=>Array.isArray(pt)?pt.map(parse):[])};
    });
    return s;
  }
  return {defaults,choices,labels,normalize,parse,duplicate};
})();
