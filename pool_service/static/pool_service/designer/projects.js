function createProjectLibrary(api){
  const el=id=>document.getElementById(id);
  const library=el('library-dialog'),saveDialog=el('save-dialog'),guard=el('switch-dialog');
  const service=['http:','https:'].includes(location.protocol);
  const projectsUrl=document.body.dataset.projectsUrl;
  let loading=0,busy=false,copyId=null;
  function textRow(message){
    const p=document.createElement('p');p.textContent=message;el('library-list').replaceChildren(p);
  }
  async function request(path,options){
    if(!service)throw Error('Для работы с библиотекой откройте конструктор в локальном сервисе.');
    let response,result;
    const url=new URL(projectsUrl||'/api/projects',location.origin);
    if(path)url.pathname=url.pathname.replace(/\/$/,'')+path+(projectsUrl?'/':'');
    const headers={...options?.headers};
    if(projectsUrl&&options?.method==='PUT')headers['X-CSRFToken']=el('estimate-transfer').elements.csrfmiddlewaretoken.value;
    try{
      response=await fetch(url,{cache:'no-store',...options,headers});result=await response.json();
    }catch{throw Error(projectsUrl?'Не удалось открыть библиотеку проектов. Проверьте подключение и вход в Service2.':'Нет связи с локальной библиотекой проектов. Проверьте, что конструктор открыт на 127.0.0.1.')}
    if(!response.ok){const error=Error(result.error||'Сервис не выполнил запрос.');error.status=response.status;throw error}
    return result;
  }
  const newDialog=el('new-project-dialog');
  let clients=[];const pickerRequests={new:0,library:0};
  function clientPicker(prefix,initial){
    const ticket=++pickerRequests[prefix];
    const select=el(prefix+'-client'),input=el(prefix+'-client-name'),entry=el(prefix+'-client-entry');
    // Option values are separate from customer names, including the two menu actions.
    const add=(name,value)=>new Option(name,value);
    function options(names){
      const selected=select.value;
      const known=[...new Set([initial,...names].filter(Boolean))].sort((a,b)=>a.localeCompare(b,'ru'));
      select.replaceChildren(add('Без клиента',''),...known.map(v=>add(v,'client:'+v)),add('Добавить клиента…','new'));
      select.value=[...select.options].some(o=>o.value===selected)?selected:'';
    }
    options(clients);select.value=initial?'client:'+initial:'';
    input.value='';entry.hidden=true;input.required=false;
    select.onchange=()=>{entry.hidden=select.value!=='new';input.required=!entry.hidden;if(input.required)input.focus()};
    if(service)request('').then(result=>{if(ticket!==pickerRequests[prefix])return;clients=result.clients||[];if(select.closest('dialog').open)options(clients)}).catch(()=>{});
  }
  function clientValue(prefix){
    const value=el(prefix+'-client').value,field=el(prefix+'-client-name');
    if(value!=='new')return value.slice(7);
    if(!field.value.trim()){field.setCustomValidity('Введите имя клиента.');field.reportValidity();return null}
    return field.value.trim();
  }
  for(const prefix of ['new','library'])el(prefix+'-client-name').oninput=e=>e.target.setCustomValidity('');
  function save(){
    const snapshot=api.snapshot();if(!snapshot)return Promise.resolve(false);
    if(saveDialog.open)return Promise.resolve(false);
    el('library-name').setCustomValidity('');el('library-name').value=snapshot.project.name;
    clientPicker('library',snapshot.project.client);el('save-copy').hidden=!api.ref().revision;
    el('library-error').hidden=true;
    saveDialog.returnValue='';saveDialog.showModal();
    el('library-name').select();
    return new Promise(resolve=>saveDialog.addEventListener('close',()=>resolve(saveDialog.returnValue==='saved'),{once:true}));
  }
  async function store(copy){
    if(busy)return;
    const field=el('library-name'),name=field.value.trim();
    if(!name){field.setCustomValidity('Введите название проекта.');field.reportValidity();return}
    const current=api.snapshot();if(!current)return;
    const client=clientValue('library');if(client===null)return;
    const document={...current,project:{...current.project,name,client}};
    const ref=copy?{id:copyId||(copyId=crypto.randomUUID()),revision:0}:api.ref();
    busy=true;saveDialog.querySelectorAll('button,input,select').forEach(n=>n.disabled=true);
    try{
      const result=await request('/'+ref.id,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:ref.revision,document})});
      api.saved(result,document,current);
      copyId=null;saveDialog.close('saved');
    }catch(error){el('library-error').textContent=error.message;el('library-error').hidden=false;if(error.status===409)el('save-copy').hidden=false}
    finally{busy=false;saveDialog.querySelectorAll('button,input,select').forEach(n=>n.disabled=false)}
  }
  el('project-form').onsubmit=e=>{e.preventDefault();store(false)};
  el('save-copy').onclick=()=>store(true);
  el('library-name').oninput=e=>e.target.setCustomValidity('');
  saveDialog.addEventListener('cancel',e=>{if(busy)e.preventDefault()});
  async function mayLeave(){
    if(!api.dirty())return 'clean';
    const doc=api.snapshot();
    el('save-first').disabled=!doc||api.pending();
    el('switch-message').textContent=api.pending()?'На чертеже есть незавершённая правка. Вернитесь к ней, чтобы применить её перед сохранением.':doc?'В проекте «'+doc.project.name+'» есть несохранённые изменения.':'В параметрах есть ошибка. Можно вернуться к проекту и исправить её.';
    guard.returnValue='';guard.showModal();
    const choice=await new Promise(resolve=>guard.addEventListener('close',()=>resolve(guard.returnValue),{once:true}));
    if(choice==='save')return (await save()&&!api.dirty())?'saved':false;
    return choice==='discard'?'discard':false;
  }
  el('stay-project').onclick=()=>guard.close('stay');
  el('discard-project').onclick=()=>guard.close('discard');
  el('save-first').onclick=()=>guard.close('save');
  async function replace(document,ref,label,prepared=api.prepare(document)){
    const choice=await mayLeave();
    if(!choice)return false;
    if(choice==='saved'&&ref?.id===api.ref().id)return true;
    api.open(prepared,ref,label);copyId=null;return true;
  }
  async function list(){
    if(!library.open)library.showModal();
    const ticket=++loading;textRow('Загрузка проектов…');
    try{
      const {projects}=await request('');
      if(!library.open||ticket!==loading)return;
      if(!projects.length){textRow('Сохранённых проектов пока нет.');return}
      const rows=projects.map(p=>{
        const row=document.createElement('button'),name=document.createElement('strong'),when=document.createElement('small');
        row.type='button';row.className='library-row';row.dataset.projectId=p.id;
        name.textContent=p.name;when.textContent=(p.client?p.client+' · ':'')+new Date(p.updated).toLocaleString('ru-RU',{dateStyle:'short',timeStyle:'short'});
        row.append(name,when);
        row.onclick=async()=>{
          const current=++loading;row.disabled=true;
          try{
            const selected=await request('/'+p.id);
            if(!library.open||loading!==current)return;
            const prepared=api.prepare(selected.document);
            library.close();
            await replace(selected.document,{id:selected.id,revision:selected.revision},'Сохранено в сервисе',prepared);
          }catch(error){if(library.open&&current===loading)textRow(error.message);else api.error(error.message)}
          finally{row.disabled=false}
        };
        return row;
      });
      el('library-list').replaceChildren(...rows);
    }catch(error){if(library.open&&ticket===loading)textRow(error.message)}
  }
  el('service-open').onclick=list;
  el('service-save').onclick=save;
  function newProject(){
    if(library.open)library.close();el('new-name').value='';el('new-name').setCustomValidity('');
    clientPicker('new','');newDialog.showModal();el('new-name').focus();
  }
  el('new-project').onclick=el('library-new').onclick=newProject;
  el('new-name').oninput=e=>e.target.setCustomValidity('');
  el('new-project-form').onsubmit=async e=>{
    e.preventDefault();
    const name=el('new-name').value.trim(),client=clientValue('new');
    if(!name){el('new-name').setCustomValidity('Введите название проекта.');el('new-name').reportValidity();return}
    if(client===null)return;
    const doc=api.blank();doc.project={...doc.project,name,client};
    try{const prepared=api.prepare(doc);newDialog.close();await replace(doc,null,'Новый проект',prepared)}
    catch(error){api.error(error.message)}
  };
  if(!service){
    for(const dialog of [library,saveDialog]){
      const link=document.createElement('a');link.textContent='Открыть локальный конструктор';link.href='http://127.0.0.1:56978/';link.target='_blank';link.rel='noopener';link.className='local-library-link';dialog.querySelector('footer').prepend(link);
    }
    for(const id of ['service-open','service-save']){
      el(id).title='Библиотека проектов доступна в локальном сервисе на 127.0.0.1';
    }
  }
  return {replace,save};
}
