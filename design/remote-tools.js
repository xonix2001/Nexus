// State is scoped to one device session and backend. No paths or RPC method names
// supplied by the app are treated as authority by the host.
let nextToolRequest=0
let nextSubmission=Date.now()*1000
const goalLabels={active:'执行中',paused:'已暂停',complete:'已完成',blocked:'遇到阻碍',usageLimited:'额度不足',budgetLimited:'已达预算'}
function paneTools(){
 return {capabilities:{},mode:null,modes:new Map(),pickedSkills:[],questions:[],steps:[],desktopTurn:null,
  operation:'',submission:null,goal:null,goalRequest:null,goalDraft:'',goalBudget:'',toolNotice:'',folderForm:null,skillForm:null}
}
function resetConversationTools(h,threadId=''){
 const {capabilities,modes}=h
 Object.assign(h,paneTools(),{capabilities,modes,mode:modes.get(threadId)||null})
}
function setRemoteMode(h,mode){
 h.mode=mode
 if(h.threadId)h.modes.set(h.threadId,mode)
 if(h===selected)tools()
}
function newRemoteTask(h,project){
 if(h.capabilities.parallel)return choose(conversation(catalogOf(h),{},project))
 resetConversationTools(h)
 Object.assign(h,{blocked:null,photo:'',effort:'',model:'',currentModel:'',checking:false,historyVersion:'',
  task:[],threadId:'',draft:'',title:project?.name||'',project:project?.id,cwd:project?.cwd||h.root,
  reading:false,cursor:null,readError:'',archived:false})
 h.effort=chooseEffort(hostEfforts(h))
 browse(h,'chat')
}
function toolTitle(title,right=btn('close','','rt.close','circle','关闭')){
 return '<div class="sheetTitle"><h2>'+title+'</h2>'+right+'</div>'
}
function toolSheet(content,id){
 sheet('<div class="rt" id="'+id+'">'+content+'</div>')
}
function showing(h,selector){
 return h===selected&&!shade.hidden&&!!$(selector)
}
function contextOf(h){
 return {threadId:h.threadId,project:h.project}
}
function submitRemote(h,payload){
 // Correlate a reconnect snapshot with this exact send, including image-only
 // and skill-only turns. Old agents have no capabilities or submission IDs.
 h.changedAt=Date.now();h.started=performance.now()
 h.turnStart=h.task.length-(payload.op==='send'?2:payload.op==='goal'?1:0)
 h.uploadPercent=null;h.received=false;h.lastSignal=h.changedAt;h.statusAt=0;h.statusRequest=null;h.recoverRun=false
 h.submission=Object.keys(h.capabilities).length?++nextSubmission:null
 routeControl(h,{...payload,submission:h.submission||undefined})
}
function projectSheet(h){
 if(h.folderForm?.creating)return renderProject(h)
 h.folderForm={root:'workspace',parts:[],name:'',existing:false,browsing:false,folders:[],path:''}
 listFolders(h)
}
function listFolders(h,more=false){
 const f=h.folderForm
 if(!more){f.folders=[];f.path='';f.more=false}
 f.error='';f.loading=true;f.request=++nextToolRequest
 route(h,{op:'folders',request:f.request,root:f.root,parts:f.parts,offset:f.folders.length})
 renderProject(h)
}
function renderProject(h){
 const f=h.folderForm
 const segment=(text,a,chosen)=>btn('',text,'rt.'+a,chosen?'chosen':'')
 const location=f.path|| (f.loading?'正在读取主机目录…':'目录不可用')
 const browse=f.browsing||f.existing
 const header=toolTitle('新建项目')+
  '<div class="rtTabs">'+segment('新建文件夹','newFolder',!f.existing)+segment('打开已有文件夹','existing',f.existing)+'</div>'
 let body=''
 if(!f.existing&&!browse){
  body='<label class="rtField">项目名称<input id="rtName" maxlength="120" autocomplete="off" placeholder="输入新文件夹名称" value="'+esc(f.name)+'"></label>'+
   '<div class="rtLabel">创建位置 · '+esc(hostName(h))+'</div>'+
   btn('folder','<span>'+esc(location)+'</span>'+icon('chevron-right'),'rt.browse','rtFolder','更改创建位置')
 }else{
  body='<div class="rtRoots">'+segment('工作区','workspace',f.root==='workspace')+segment('个人目录','home',f.root==='home')+'</div>'+
   '<div class="row rtPath">'+(f.parts.length?btn('arrow-left','','rt.up','circle','上一级'):icon('folder'))+
   '<small dir="auto">'+esc(location)+'</small></div>'+
   '<div id="rtDirectories">'+f.folders.map((name,i)=>item('folder',esc(name),'rt.dir:'+i,'','chevron-right')).join('')+
   (f.loading?'<p><small>正在读取…</small></p>':f.more?btn('','显示更多文件夹','rt.more'):!f.folders.length&&!f.error?'<p><small>这里没有可选的子文件夹</small></p>':'')+'</div>'
 }
 const label=f.creating?'正在保存…':f.existing?'打开此文件夹':browse?'选择此位置':'创建并打开'
 const disabled=f.loading||!f.path||f.creating||(f.existing&&!f.parts.length)
 const submit='<button data-a="rt.confirmProject" class="solid" '+(disabled?'disabled':'')+'>'+label+'</button>'
 const note=f.error|| (f.existing?'进入要打开的文件夹，再确认。原有文件会保留。':'')
 const scroll=$('#rtDirectories')?.scrollTop||0
 const focus=document.activeElement?.id==='rtName'&&!f.creating?$('#rtName').selectionStart:null
 toolSheet(header+body+'<small class="'+(f.error?'rtError':'rtHelp')+'" role="status">'+esc(note)+'</small>'+submit,'rtProject')
 if($('#rtDirectories'))$('#rtDirectories').scrollTop=scroll
 if($('#rtName'))$('#rtName').oninput=e=>f.name=e.target.value
 if(focus!=null&&$('#rtName')){$('#rtName').focus();$('#rtName').setSelectionRange(focus,focus)}
}
function projectAction(h,a){
 const f=h.folderForm
 if(!f)return
 if(f.creating){shade.hidden=false;return toast('正在保存项目，请稍候')}
 if(a==='newFolder'||a==='existing'){
  f.existing=a==='existing';f.browsing=false
 }else if(a==='browse')f.browsing=true
 else if(a==='workspace'||a==='home'){
  f.root=a;f.parts=[];return listFolders(h)
 }else if(a==='up'){
  f.parts.pop();return listFolders(h)
 }else if(a.startsWith('dir:')){
  const name=f.folders[+a.slice(4)]
  if(!name)return
  f.parts.push(name);return listFolders(h)
 }else if(a==='more')return listFolders(h,true)
 else if(a==='confirmProject'){
  if(f.browsing&&!f.existing){f.browsing=false;return renderProject(h)}
  f.name=f.name.trim()
  if(!f.existing&&!f.name){shade.hidden=false;$('#rtName').focus();return toast('请填写项目名称')}
  if(f.loading||!f.path||f.existing&&!f.parts.length)return
  f.creating=true;f.request=++nextToolRequest;f.error=''
  route(h,{op:'createProject',request:f.request,root:f.root,parts:f.parts,existing:f.existing,name:f.name})
 }
 renderProject(h)
}
function showAttachments(h){
 const plan=h?.mode==='plan',goal=h?.goal,skills=h?.pickedSkills.length||0
 const photos=!h||h.imageInput?'<div class="rtMedia">'+btn('takePhoto','拍照','camera')+btn('pickPhoto','上传图片','gallery')+'</div>':''
 function shortcut(key,title,detail='',badge=''){
  if(!h?.capabilities[key])return ''
  const off=key==='compact'&&!h.threadId
  const state=key==='plan'?'role="switch" aria-checked="'+plan+'"':off?'disabled':''
  const label=title.replace('<wbr>','')+(detail?'，'+detail:'')
  return '<button data-a="rt.'+key+'" aria-label="'+label+'" '+state+'>'+
   '<i aria-hidden="true">'+icon(key==='skills'?'skill':key)+(badge?'<b>'+(badge===true?'':badge)+'</b>':'')+'</i>'+
   '<span>'+title+'</span></button>'
 }
 const shortcuts=shortcut('plan','计划模式','',plan?icon('check'):'')+
  shortcut('goal','目标模式',goal?goalLabels[goal.status]:'',goal?.status==='active')+
  shortcut('skills','Skill',skills?'已选 '+skills+' 项':'',skills)+
  shortcut('compact','压缩<wbr>上下文',h?.threadId?'':'发送首条消息后可用')
 if(!photos&&!shortcuts)return toast('请先更新这台主机的 Nexus 代理')
 sheet('<div id="rtMenu" role="dialog" aria-label="'+(shortcuts?'附件与远控工具':'添加图片')+'">'+
  btn('','','rt.close','rtHandle','收起面板')+photos+
  (shortcuts?'<div class="rtShortcuts">'+shortcuts+'</div>':'')+'</div>','remoteActions')
}
function confirmCompact(h){
 if(!h.threadId)return toast('请先打开有历史的会话')
 toolSheet(toolTitle('压缩上下文')+'<div class="rtInfo">'+icon('compact')+'<span>'+esc(h.title||'当前会话')+'</span></div>'+
  '<p>主机会总结这条会话的前文，释放上下文空间。部分细节可能被省略，输入框中的草稿会保留。</p>'+
  btn('','开始压缩','rt.runCompact','solid'),'rtCompact')
}
function skillSheet(h,force=false){
 const state=h.skillForm={request:++nextToolRequest,choices:[],selected:[...h.pickedSkills],loading:true,query:''}
 toolSheet(toolTitle('选择 Skill',btn('refresh','','rt.reloadSkills','circle','刷新技能'))+
  '<div class="rtSearch">'+icon('search')+'<input id="rtQuery" placeholder="搜索技能名称或用途" aria-label="搜索技能"></div>'+
  '<small class="rtHelp" id="rtSkillCount"></small><div id="rtSkills"></div>'+
  '<div class="rtBottom">'+btn('','取消','rt.close')+btn('','完成','rt.applySkills','solid')+'</div>','rtSkillPicker')
 $('#rtQuery').oninput=e=>{state.query=e.target.value;renderSkills(h)}
 renderSkills(h)
 route(h,{op:'skills',request:state.request,...contextOf(h),force})
}
function renderSkills(h){
 const f=h.skillForm
 const isAgy=h.backend==='antigravity'
 const group={repo:'项目',user:'个人',system:'系统',admin:'管理'}
 const q=f.query.trim().toLowerCase()
 const rows=f.choices.map((s,i)=>{
  if(q&&![s.name,s.label,s.description].join(' ').toLowerCase().includes(q))return ''
  const on=f.selected.some(x=>x.id===s.id)
  return '<button data-a="rt.pick:'+i+'" aria-pressed="'+on+'"><span><strong>'+esc(s.label||s.name)+'</strong>'+
   (s.label&&s.label!==s.name?'<em>'+esc(s.name)+'</em>':'')+
   (s.description?'<small>'+esc(s.description)+'</small>':'')+'</span>'+
   (on?icon('check'):'<em>'+esc(group[s.scope]||'')+'</em>')+'</button>'
 }).join('')
 $('#rtSkills').innerHTML=f.loading?'<p>正在读取项目技能…</p>':rows||'<p>'+esc(f.error||(q?'没有匹配的技能':'这个项目还没有可用技能'))+'</p>'
 $('#rtSkillCount').textContent=backendName(h.backend)+' · '+f.choices.length+' 项'+(isAgy?' · 单选':' · 已选 '+f.selected.length+' / 6')
 $('[data-a="rt.applySkills"]').disabled=f.loading||!!f.error
}
function pickSkill(h,index){
 const f=h.skillForm,s=f.choices[index]
 if(!s)return
 if(f.selected.some(v=>v.id===s.id))f.selected=f.selected.filter(v=>v.id!==s.id)
 else if(h.backend==='antigravity')f.selected=[s]
 else if(f.selected.length===6)return toast('一次最多选择 6 项技能')
 else f.selected.push(s)
 const scroll=$('#rtSkills').scrollTop
 renderSkills(h)
 $('#rtSkills').scrollTop=scroll
}

function loadGoal(h,action='get'){
 if(!h.threadId||!h.capabilities.goal||h.backend!=='codex')return
 h.goalRequest=++nextToolRequest
 const sendGoal=action==='get'?route:routeControl
 sendGoal(h,{op:'goal',action,threadId:h.threadId,request:h.goalRequest})
}
function showGoal(h){
 if(!h.busy&&h.threadId&&h.backend==='codex'&&!h.goalRequest)loadGoal(h)
 goalSheet(h)
}
function goalStats(g){
 if(!g)return ''
 const n=v=>Number(v||0).toLocaleString()
 const used=n(g.tokensUsed),budget=g.tokenBudget,time=Number(g.timeUsedSeconds||0)
 return '<div class="rtStats"><span>'+used+(budget?' / '+n(budget):'')+' tokens</span><span>'+
  (time>=60?Math.floor(time/60)+' 分 ':'')+time%60+' 秒</span></div>'+
  (budget?'<div class="rtTrack"><i style="width:'+Math.min(100,Math.max(0,100*g.tokensUsed/budget))+'%"></i></div>':'')
}
function goalSheet(h){
 const g=h.goal,isAgy=h.backend==='antigravity'
 let body=''
 if(h.goalRequest){
  body='<p>正在读取目标…</p>'
 }else if(g){
  const active=g.status==='active',limit=g.status==='budgetLimited'
  body='<div class="rtGoalCard '+(limit?'limit':'')+'"><strong>'+icon('goal')+esc(goalLabels[g.status]||g.status)+'</strong><p>'+esc(g.objective)+'</p>'+
   (isAgy?'':goalStats(g))+'</div>'
  if(isAgy)body+='<small class="rtHelp">Antigravity 会持续执行，停止会取消本轮任务。</small>'+btn('stop','停止执行','stop','solid')
  else if(active)body+='<small class="rtHelp">暂停后，当前一轮可继续执行至结束。要立即中断，请使用输入框的停止按钮。</small>'+btn('','暂停目标','rt.pause','solid')
  else if(h.busy)body+='<p>正在结束当前一轮…</p>'
  else {
   if(limit)body+='<label class="rtField">新的总预算<input id="rtMoreBudget" inputmode="numeric" maxlength="10" aria-describedby="rtBudgetError" placeholder="高于已用的 '+Number(g.tokensUsed).toLocaleString()+' tokens"></label>'+
    '<small id="rtBudgetError" role="alert" class="rtError"></small>'+
    '<small class="rtHelp">预算按轮检查，最后一轮可能超出设定值。</small>'+btn('','增加预算并继续','rt.resume','solid')
   else if(g.status!=='complete')body+=btn('','继续目标','rt.resume','solid')
   body+=btn('','清除目标','rt.clear','rtDanger')
  }
 }else{
  body='<label class="rtField">要完成什么？<textarea id="rtObjective" maxlength="4000" rows="4" placeholder="描述目标及完成标准">'+esc(h.goalDraft||'')+'</textarea></label>'+
   (isAgy?'':'<label class="rtField">Token 预算 <small>可选</small><input id="rtBudget" inputmode="numeric" maxlength="10" aria-describedby="rtBudgetError" placeholder="留空则不设上限" value="'+esc(h.goalBudget||'')+'"></label>'+
    '<small id="rtBudgetError" role="alert" class="rtError"></small>')+
   '<small class="rtHelp">启动后将退出计划模式，主机可连续执行多轮并消耗额度。'+
   (isAgy?'可随时停止。':'预算按轮检查，最后一轮可能超出设定值。')+'草稿和附件不会一起发送。</small>'+btn('goal','启动目标','rt.startGoal','solid')
 }
 toolSheet(toolTitle('目标模式')+body,'rtGoal')
 if($('#rtObjective'))$('#rtObjective').oninput=e=>h.goalDraft=e.target.value
 const budget=$('#rtBudget, #rtMoreBudget')
 if(budget)budget.oninput=()=>{
  if(budget.id==='rtBudget')h.goalBudget=budget.value
  budget.removeAttribute('aria-invalid')
  $('#rtBudgetError').textContent=''
 }
}
function validBudget(value,used=0){
 if(/^[1-9]\d*$/.test(value)&&Number(value)>used&&Number(value)<=2147483647)return true
 shade.hidden=false
 const input=$('#rtBudget, #rtMoreBudget')
 if(input){
  input.setAttribute('aria-invalid','true')
  $('#rtBudgetError').textContent=Number(value)>2147483647?'预算不能超过 2,147,483,647 tokens':
    used?'新总预算需为大于 '+Number(used).toLocaleString()+' 的整数':'请填写正整数，或留空不设上限'
  input.focus()
 }
 return false
}
function runTool(h,operation,fields={}){
 if(h.busy||h.archived||h.reading||h.view!=='chat'||!h.session||!h.device)return
 h.operation=operation;h.toolNotice='';h.steps=[];h.checking=false;h.goalRequest=null
 h.historyVersion='';h.busy=true
 if(operation==='goal'){
  if(h.backend==='antigravity')h.goal={status:'active',objective:fields.objective}
  h.task.push({role:'assistant',text:''})
 }
 submitRemote(h,{op:operation,...contextOf(h),...(operation==='goal'?{model:h.model,effort:h.effort}:{}),...fields})
 messages();tools()
}
function startGoal(h){
 const objective=$('#rtObjective')?.value.trim()
 if(!objective){shade.hidden=false;$('#rtObjective')?.focus();return toast('请填写目标')}
 const budget=$('#rtBudget')?.value.trim()
 if(budget&&!validBudget(budget))return
 runTool(h,'goal',{action:'start',objective,tokenBudget:budget?Number(budget):undefined})
}
function questionSheet(h){
 const request=h.questions[0]
 if(!request)return
 toolSheet(toolTitle('需要你确认')+request.questions.map((q,i)=>
  '<div class="rtQuestion"><small>'+esc(q.header||'问题 '+(i+1))+'</small><strong>'+esc(q.question)+'</strong>'+
  (q.options||[]).map((o,j)=>'<button data-a="rt.option:'+i+':'+j+'" aria-pressed="false"><span>'+esc(o.label)+
   (o.description?'<small>'+esc(o.description)+'</small>':'')+'</span>'+icon('check')+'</button>').join('')+
  '<input class="rtReply" type="'+(q.isSecret?'password':'text')+'" autocomplete="off" placeholder="'+(q.options?.length?'或输入其他回答':'输入回答')+'" maxlength="4000" aria-label="问题 '+(i+1)+' 的回答"></div>').join('')+
  btn('',request.followUp?'发送为后续消息':'提交回答','rt.answer','solid'),'rtQuestions')
 $('#rtQuestions').dataset.request=String(request.id)
 aside.querySelectorAll('.rtReply').forEach(el=>el.oninput=()=>{
  el.parentElement.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed','false'))
 })
}
function answerQuestions(h){
 const r=h.questions[0]
 if(!r||$('#rtQuestions')?.dataset.request!==String(r.id))return
 const answers=[...aside.querySelectorAll('.rtReply')].map((el,i)=>{
  const chosen=el.parentElement.querySelector('[aria-pressed="true"]')
  return chosen?r.questions[i].options[+chosen.dataset.a.split(':')[2]].label:el.value.trim()
 })
 if(answers.length!==r.questions.length||answers.some(v=>!v)){shade.hidden=false;return toast('请回答所有问题')}
 aside.innerHTML=''
 if(r.followUp){
  const text=r.questions.map((q,i)=>q.question+' '+answers[i]).join('\n')
  if(h.busy||h.archived||h.reading||text.length>32000)return toast('请检查会话状态和回答长度')
  launchRemote(h,text,undefined,[],false,h)
  messages();tools()
 }else if(h.desktopTurn){
  route(h,{op:'desktopAnswer',id:r.id,threadId:h.threadId,turnId:h.desktopTurn,answers})
 }else routeControl(h,{op:'answer',id:r.id,threadId:h.threadId,answers})
}
function toolStatus(h){
 const g=h.goal,q=h.questions[0]
 const limited=g&&['blocked','budgetLimited','usageLimited'].includes(g.status)
 const status=g?btn('goal','<span>'+esc(goalLabels[g.status]||'目标')+' · '+esc(g.objective)+'</span>'+icon('chevron-right'),'rt.goal','rtBanner goal'+(limited?' limit':''),'查看目标'):''
 const ask=q?btn('plan','<span>'+esc(q.questions[0].question)+'</span><b>'+(q.followUp?'补充回答':'回答')+'</b>','rt.questions','rtBanner ask','回答问题'):''
 const visible=h.pickedSkills.map((s,i)=>btn('skill','<span>'+esc(s.name)+'</span>'+icon('close'),'rt.remove:'+i,'rtChip','移除 '+esc(s.name))).join('')
 return status+ask+(visible?'<div class="row rtSelection">'+visible+'</div>':'')+
  (h.operation==='compact'?'<div class="live" role="status"><span>正在压缩上下文…</span></div>':'')
}
function taskFooter(h){
 const active=h.busy||h.desktopTurn
 const progress=h.steps.length&&active
 const done=h.steps.filter(s=>s.status==='completed').length
 const steps=progress?'<div class="rtSteps" role="status"><strong>任务进度 · '+done+' / '+h.steps.length+' 已完成</strong>'+h.steps.map(s=>'<div class="'+(s.status==='completed'?'done':s.status==='inProgress'?'current':'')+'">'+
  (s.status==='completed'?icon('check'):'<i></i>')+'<span>'+esc(s.step)+'</span></div>').join('')+'</div>':''
 const notice=h.toolNotice==='上下文已压缩'&&h.task.at(-1)?.event?.compact?'':h.toolNotice
 let status=''
 if(active&&!progress){
  const rows=h.busy?h.task.slice(h.turnStart||0):h.task.filter(m=>m.turn===h.desktopTurn)
  const events=rows.flatMap(m=>m.event?[m.event]:m.events||[])
  const live=events.findLast(e=>e.running)
  const n=events.filter(e=>!e.running&&!e.failed&&e.kind!=='reasoning').length
  const current=h.questions.length?'等待你回答':live?actions[live.kind]?.[1]:h.desktopTurn?'电脑正在执行':'正在执行'
  if(h.desktopTurn||n||live)status='<div class="rtNow" role="status">'+(n?'已完成 '+n+' 项操作 · ':'')+(current||'正在执行')+'</div>'
 }
 if(h.desktopTurn&&h.desktopHint)status+='<div class="rtNotice">'+esc(h.desktopHint)+'</div>'
 return steps+status+(notice?'<div class="rtNotice" role="status">'+esc(notice)+'</div>':'')
}
function handleSlash(h,text){
 if(!h||h.busy||!text.startsWith('/'))return false
 const match=text.match(/^\/(compact|plan|goal|skills?)(?:\s+([\s\S]+))?$/i)
 if(!match)return false
 const cmd=match[1].toLowerCase().replace(/^skill$/,'skills'),arg=match[2]||''
 if(arg&&cmd!=='goal'&&cmd!=='plan')return false
 if(!h.capabilities[cmd]){toast('此主机暂不支持该工具');return true}
 $('textarea').value=cmd==='plan'?arg:''
 $('textarea').dispatchEvent(new Event('input',{bubbles:true}))
 if(cmd==='plan'){
  setRemoteMode(h,arg||h.mode!=='plan'?'plan':'default')
  if(arg)remoteSend(arg)
 }else if(cmd==='goal'){if(arg)h.goalDraft=arg;showGoal(h)}
 else if(cmd==='compact')confirmCompact(h)
 else skillSheet(h)
 return true
}
function remoteToolAction(h,a){
 if(a==='close')return
 if(a==='questions')return questionSheet(h)
 if(a.startsWith('option:')){
  shade.hidden=false
  const [,i,j]=a.split(':')
  const group=aside.querySelectorAll('.rtQuestion')[+i]
  group.querySelectorAll('button').forEach((el,k)=>el.setAttribute('aria-pressed',String(k===+j)))
  group.querySelector('input').value=''
  return
 }
 if(a==='answer')return answerQuestions(h)
 if(a==='goal'&&(!h.busy||h.operation==='goal'))return showGoal(h)
 if(a==='pause')return loadGoal(h,'pause')
 if(h.busy)return toast('请先等待当前任务结束')
 if(a==='newProject')return projectSheet(h)
 if(h.view==='projects')return projectAction(h,a)
 if(a==='plan'){
  return setRemoteMode(h,h.mode==='plan'?'default':'plan')
 }
 if(a==='usePlan'){
  setRemoteMode(h,'default')
  const input=$('textarea')
  input.value=['请按照上面的计划执行。',input.value].filter(Boolean).join('\n')
  input.dispatchEvent(new Event('input',{bubbles:true}));input.focus()
  return
 }
 if(a==='compact')return confirmCompact(h)
 if(a==='runCompact'&&h.threadId)return runTool(h,'compact')
 if(a==='startGoal')return startGoal(h)
 if(a==='resume'){
  const value=$('#rtMoreBudget')?.value.trim()
  if(h.goal?.status==='budgetLimited'&&!validBudget(value||'',h.goal.tokensUsed))return
  return runTool(h,'goal',{action:'resume',tokenBudget:value?Number(value):undefined})
 }
 if(a==='clear')return toolSheet(toolTitle('清除目标？')+'<p>会话和已有消息将保留。清除后无法继续这个目标。</p>'+btn('','确认清除','rt.confirmClear','solid'),'rtClear')
 if(a==='confirmClear')return loadGoal(h,'clear')
 if(a==='skills'||a==='reloadSkills')return skillSheet(h,a==='reloadSkills')
 if(a.startsWith('pick:')){shade.hidden=false;return pickSkill(h,+a.slice(5))}
 if(a==='applySkills'){h.pickedSkills=h.skillForm.selected;h.skillForm=null;return tools()}
 if(a.startsWith('remove:')){h.pickedSkills.splice(+a.slice(7),1);return tools()}
}

// Only consume replies for the same pane and the request that opened the sheet.
function remoteToolEvent(h,p){
 if(p.type==='folders'||p.type==='projectCreated'||(p.type==='toolError'&&['folders','createProject'].includes(p.op))){
  const f=h.folderForm
  if(!f||p.request!==f.request)return true
  f.loading=f.creating=false
  if(p.type==='projectCreated'){
   h.projects=[p.project,...h.projects.filter(x=>x.id!==p.project.id)]
   h.open.add(p.project.id);h.closed.delete('projects');h.version=''
   h.folderForm=null
   if(showing(h,'#rtProject')&&h.view==='projects')newRemoteTask(h,p.project)
   else if(selected===h&&h.view==='projects')projectView(h)
   if(selected!==h&&catalogOf(selected)!==h)toast('已打开项目 · '+p.project.name)
   return true
  }
  if(p.type==='toolError')f.error=p.message
  else{f.path=p.path;f.more=p.more;f.folders.push(...p.folders)}
  if(showing(h,'#rtProject'))renderProject(h)
  return true
 }
 if(p.type==='skills'||(p.type==='toolError'&&p.op==='skills')){
  const f=h.skillForm
  if(!f||p.request!==f.request)return true
  f.loading=!!p.more;f.error=p.message
  f.choices.push(...p.skills||[])
  if(!p.more&&!f.error)f.selected=f.selected.filter(s=>f.choices.some(x=>x.id===s.id))
  if(showing(h,'#rtSkillPicker'))renderSkills(h)
  return true
 }
 if(p.type==='goal'||(p.type==='toolError'&&p.op==='goal')){
  if(p.threadId!==h.threadId||p.request!=null&&p.request!==h.goalRequest)return true
  h.goalRequest=null
  if(p.type==='goal'){
   h.goal=p.goal
   if(h.goal){h.goalDraft='';h.goalBudget=''}
  }
  if(showing(h,'#rtGoal'))goalSheet(h)
  if(p.type==='toolError'&&selected===h)toast(p.message)
  if(selected===h)tools()
  return true
 }
 if(p.type==='toolError'){if(selected===h)toast(p.message);return true}
 if(p.type==='desktopState'){
  if(h.busy||p.threadId!==h.threadId||h.archived)return true
  const next=p.turnId||null
  if(!next&&!h.desktopTurn)return true
  const questions=p.connected?p.questions||[]:[]
  const hint=p.other?'另一台手机正在处理此任务':!p.connected&&p.questions?.length?'请连接电脑上的共享 Codex 服务后回答':''
  if(h.desktopTurn===next&&h.desktopHint===hint&&JSON.stringify(h.steps)===JSON.stringify(p.steps||[])&&
    JSON.stringify(h.questions)===JSON.stringify(questions))return true
  h.desktopTurn=next;h.steps=p.steps||[];h.questions=questions;h.desktopHint=hint
  if(showing(h,'#rtQuestions')&&$('#rtQuestions').dataset.request!==String(questions[0]?.id)){
   shade.hidden=true;aside.innerHTML=''
  }
  if(selected===h){tools();messages(true)}
  else refreshRunBadges(h)
  return true
 }
 if(p.type==='question'||p.type==='resolved'){
  if(p.threadId!==h.threadId||!h.busy)return true
  h.questions=h.questions.filter(q=>q.id!==p.id)
  if(p.type==='question')h.questions.push(p)
  else{
   h.approvals=h.approvals.filter(q=>q.id!==p.id)
   if(showing(h,'#rtQuestions')&&$('#rtQuestions').dataset.request===String(p.id)){
    shade.hidden=true;aside.innerHTML=''
   }
  }
  if(selected===h){tools();if(p.type==='resolved')messages(true)}
  else refreshRunBadges(h)
  return true
 }
 if(p.type==='steps'){
  if(h.busy){h.steps=p.steps||[];if(selected===h)messages(true)}
  return true
 }
 return false
}
function completeRemoteTurn(h,result){
 const final=h.task.at(-1)
 if(!['assistant','plan'].includes(final?.role)||!final.text?.trim()||final.phase==='commentary')return
 const start=h.turnStart
 if(!Number.isInteger(start)||start<0||start>=h.task.length)return
 const turn=result.turnId||'submission-'+(h.submission??h.started??performance.now())
 for(let i=start;i<h.task.length;i++)h.task[i].turn=turn
 final.completed=true
 final.durationMs=result.durationMs??(h.started!=null?performance.now()-h.started:null)
}
function snapshotTask(h,last){
 const op=last.operation||'send'
 h.operation=h.busy?op:''
 h.submission=last.submission||null
 h.goal=last.goal||null;h.mode=last.mode||null;h.steps=last.steps||[]
 if(h.busy&&op==='goal'&&h.backend==='antigravity')h.goal={objective:last.text,status:'active'}
 h.task=op==='send'?[{role:'user',text:last.text,skills:last.skills||[]}]:[]
 h.turnStart=0
 if(op!=='compact'){
  const text=last.answer||last.error||'',events=last.events||[]
  const at=last.answerStart
  const split=Number.isInteger(at)&&at>=0&&at<text.length
  if(split&&(at||events.some(e=>e.at<=at))){
   h.task.push({role:'assistant',text:text.slice(0,at),events:events.filter(e=>e.at<=at)})
  }
  h.task.push({role:last.plan?'plan':'assistant',text:split?text.slice(at):text,
   id:last.answerId,phase:last.phase,events:split?events.filter(e=>e.at>at).map(e=>({...e,at:e.at-at})):events})
  if(!h.busy&&!last.error&&!last.reason)completeRemoteTurn(h,last)
 }
 if(op==='compact'&&!h.busy)h.toolNotice=last.error||'上下文已压缩'
}
function finishRemoteTool(h,p){
 const op=p.operation||h.operation
 h.operation='';h.submission=null;h.questions=[];h.steps=[]
 if(showing(h,'#rtQuestions')){shade.hidden=true;aside.innerHTML=''}
 if(op!=='goal'&&op!=='compact')return false
 if(op==='goal'){
  if(h.task.at(-1)?.role==='assistant'&&!h.task.at(-1).text)h.task.pop()
  if(h.backend==='antigravity'){
   h.goal=null
   if(!p.error)h.goalDraft=''
  }else if(h.threadId)loadGoal(h)
  if(showing(h,'#rtGoal'))goalSheet(h)
 }
 h.toolNotice=p.error||(op==='compact'?'上下文已压缩':'')
 h.historyVersion=''
 return true
}
