// A catalog belongs to a host/backend. Its child conversations share catalogs
// and transport state, but each has its own composer, stream and controls.
let nextView=0
const catalogOf=h=>h?.catalog||h
const conversations=h=>h?.capabilities.parallel?[...catalogOf(h).views.values()]:[h]
const byThread=(root,tid)=>tid&&conversations(root).find(h=>h.threadId===tid)
const hasDraft=h=>!!(h.queued?.length||h.draft||h.photo||h.pickedSkills.length||h.goalDraft||h.blocked||!h.threadId&&h.mode==='plan')
const needsReply=h=>!!(h.questions.length||h.approvals.length)
const isPinned=h=>h.busy||h.unread||hasDraft(h)||needsReply(h)||!h.threadId&&!!h.toolNotice
function projectName(h){
 return h.projects.find(p=>p.id===h.project)?.name||h.projectName||'默认工作区'
}
function remoteTitle(h){
 return h.title||h.task.findLast(m=>m.role==='user')?.text||h.goal?.objective||h.draft||
  (h.photo?'图片任务':h.pickedSkills[0]?.name)||'新建 '+backendName(h.backend)+' 任务'
}
function conversation(root,t={},project){
 const {capabilities,modes,...tools}=paneTools()
 const h=Object.assign(Object.create(root),tools,{catalog:root,key:++nextView,view:'chat',
  threadId:t.id||'',title:t.title||'',cwd:t.cwd||root.root,project:t.project||project?.id,
  projectName:project?.name||'',archived:!!t.archived,model:'',currentModel:t.model||'',
  task:[],draft:'',photo:'',processingPhoto:false,blocked:null,busy:false,unread:false,approvals:[],
  checking:false,reading:false,historyVersion:'',readError:'',cursor:null,chunk:''})
 h.effort=chooseEffort(hostEfforts(h),t.effort)
 h.mode=root.modes.get(h.threadId)||null
 root.views.set(h.key,h)
 return h
}
function rememberView(h,keepEmpty=false){
 if(h?.view!=='chat')return
 h.draft=$('.compose textarea').value
 if(h.catalog){
  h.scroll=main.scrollHeight-main.scrollTop-main.clientHeight>100?main.scrollTop:null
  // Drop empty new views. Bound the number of retained idle histories without
  // evicting an unsent draft, in-flight request, or an unseen result.
  const views=h.catalog.views
  if(!keepEmpty&&!h.threadId&&!isPinned(h)&&!h.task.length)views.delete(h.key)
  const idle=[...views.values()].filter(v=>v!==h&&!isPinned(v))
  for(const old of idle.slice(0,-8))views.delete(old.key)
 }
}
function showProjects(h){
 if(!h.capabilities.parallel){browse(h,'projects');return sync()}
 choose(catalogOf(h))
}
function openThread(h,t){
 const root=catalogOf(h)
 const existing=byThread(root,t.id)
 choose(existing||conversation(root,t))
}
function inProgress(root,match){
 if(!root.capabilities.parallel)return ''
 const rows=conversations(root).filter(h=>isPinned(h)&&match(projectName(h)+' '+remoteTitle(h)))
 const rank=h=>needsReply(h)?0:h.busy?1:h.unread?2:3
 rows.sort((a,b)=>rank(a)-rank(b)||b.key-a.key)
 if(!rows.length)return ''
 return '<div class="runLabel">当前对话 <b>'+rows.length+'</b></div><div class="runList">'+rows.map(h=>{
  const state=needsReply(h)?stateText(h):h.busy?'执行中':h.unread?'新回复':hasDraft(h)?'草稿':'已结束'
  const cls=needsReply(h)?'waiting':h.busy?'running':h.unread?'reply':''
  return btn('','<span>'+esc(remoteTitle(h).slice(0,100))+'<small>'+esc(projectName(h))+'</small></span>'+
   '<b class="runState '+cls+'"><i></i>'+state+'</b>','resume:'+h.key,'runRow',esc(projectName(h)+' · '+state+' · '+remoteTitle(h).slice(0,64)))
 }).join('')+'</div>'
}
function refreshRunBadges(h){
 refreshWork()
 if(!remote)return
 if(!selected)return deviceList()
 if(selected.host!==h.host)return
 if(selected.view==='projects')projectView(selected)
}
function routeControl(h,payload){
 route(h,h.capabilities.parallel?{...payload,parallel:true,threadId:h.threadId,submission:h.submission||undefined}:payload)
}
function eventView(root,p){
 if(!root.capabilities.parallel)return root
 if(p.submission!=null){
  const h=conversations(root).find(v=>v.submission===p.submission)
  if(!h||p.type!=='thread'&&p.threadId&&h.threadId&&p.threadId!==h.threadId)return null
  return h
 }
 if(p.type==='skills'||p.type==='toolError'&&p.op==='skills')
  return conversations(root).find(h=>h.skillForm&&h.skillForm.request===p.request)
 if(p.threadId&&['history','historyError','unchanged','goal','toolError','desktopState'].includes(p.type))
  return byThread(root,p.threadId)
 if(['thread','done','delta','messageEnd','activity','activityEnd','approval','question','resolved','steps'].includes(p.type))return null
 return root
}
function requestCatalog(root){
 root.syncing=true;root.syncAt=Date.now();root.catalogError=''
 const state=resumeViews.get(root.id)
 const saved=state?.session===root.session&&state.panes?.[root.backend]
 const recover=saved?.views?.filter(h=>h.busy&&h.submission).map(h=>h.submission)
 route(root,{op:'list',parallel:true,recover})
}
function saveConversations(root){
 const {open,closed,expanded,search,modes}=root
 // Keep in memory only, and only for the same authenticated host session.
 return {open,closed,expanded,search,modes,current:root.current?.key,
  views:conversations(root).map(h=>({...h,projectName:projectName(h),catalog:undefined}))}
}
function applyRunSnapshot(root,h,s,t,focused){
  const sentIndex=h.busy&&h.operation==='send'?h.task.findLastIndex(m=>m.role==='user'):-1
  const sending=h.task[sentIndex]
  const earlier=sentIndex>0?h.task.slice(0,sentIndex):h.busy&&h.operation==='compact'?h.task:[]
  h.busy=!!s.busy;h.threadId=s.threadId||h.threadId
  h.project=s.project||t?.project||h.project
  if(t&&!h.title)h.title=t.title
  h.questions=s.questions||[];h.approvals=s.approvals||[]
  h.unread=!h.busy&&!focused
  h.uploadPercent=s.uploadPercent;h.received=true;h.lastSignal=Date.now();h.statusRequest=null;h.recoverRun=false
  h.readError='';h.historyVersion=''
  snapshotTask(h,s.last)
  if(!h.busy||h.queued?.some(q=>q.steering))pauseQueue(h,s.last.steered)
  const user=h.task.find(m=>m.role==='user')
  if(user&&sending){
   user.image=sending.image;user.skills=sending.skills||user.skills
   if(sending.text?.startsWith(user.text+'\n\n补充引导 · '))user.text=sending.text
  }
  if(h.mode&&h.threadId)root.modes.set(h.threadId,h.mode)
  if(!h.busy){
   h.submission=null
   if(s.last.reason&&user)restoreUnsent(h,s.last)
  }
  if(earlier.length){h.task.unshift(...earlier);h.turnStart+=earlier.length}
}
function restoreConversations(root,savedHost){
 const d=root.host,saved=savedHost?.session===d.session&&savedHost.panes?.[root.backend]
 const snapshots=new Map(root.snapshots.map(s=>[s.submission,s]))
 root.snapshots=[]
 if(saved?.views){
  delete savedHost.panes[root.backend]
  for(const key of ['open','closed','expanded','search','modes'])root[key]=saved[key]
  for(const view of saved.views){
   const h=conversation(root)
   root.views.delete(h.key)
   Object.assign(h,view,{catalog:root,reading:false,checking:false,chunk:'',processingPhoto:false,
    goalRequest:null,skillForm:null,approvals:[],questions:[],olderLoading:false,wantOlder:false})
   root.views.set(h.key,h)
   if(saved.current===h.key)root.current=h
   const snap=h.busy&&snapshots.get(h.submission)
   if(h.busy&&!snap){
    pauseQueue(h)
    h.busy=false;h.steps=[];h.submission=null
    if(h.operation==='send'){
     const i=h.task.findLastIndex(m=>m.role==='user')
     if(i>=0){
      const sending=h.task.splice(i)[0]
      h.draft=[sending.text,h.draft].filter(Boolean).join('\n')
      h.photo=sending.image||h.photo;h.pickedSkills=sending.skills||h.pickedSkills
     }
    }
    h.operation='';h.toolNotice='未确认主机是否收到请求，请先检查会话。没有自动重发。'
   }
  }
 }
 for(const s of snapshots.values()){
  if(!s.last)continue
  const t=root.threads.find(t=>t.id===s.threadId)
  let h=conversations(root).find(v=>v.submission===s.submission)
  if(!h)h=byThread(root,s.threadId)||conversation(root,t)
  applyRunSnapshot(root,h,s,t,savedHost?.focus&&root.current===h&&remote)
 }
 if(savedHost&&(savedHost.session!==d.session||!Object.keys(savedHost.panes).length))resumeViews.delete(d.id)
 if(saved&&savedHost.focus&&savedHost.backend===root.backend&&remote&&!selected&&(shade.hidden||offlineView?.id===d.id)){
  d.backend=root.backend
  choose(root.current||root)
 }else if(selected===root)projectView(root)
 else refreshRunBadges(root)
}

// Inline device marks also work offline in the packaged WebView.
function deviceLogo(d){
 const svg=(name,paths)=>'<svg role="img" aria-label="'+name+'" viewBox="0 0 32 32" fill="currentColor">'+paths+'</svg>'
 if(d.id==='mac'||/^mac/i.test(d.id))return svg('Apple',
  '<path d="M21.7 2.3c.2 1.9-.7 4-1.9 5.3-1.2 1.3-3 2.2-4.9 2 .1-1.8.8-3.6 2.1-5 1.3-1.3 3-2.1 4.7-2.3ZM26.5 11.8a6.9 6.9 0 0 0-3.4 5.9c0 2.9 1.8 5.1 4.2 6.1-.6 1.8-1.5 3.4-2.8 5-1 1.1-2 1.8-3.5 1.8-1.7 0-2.8-1.1-5.1-1.1-2.2 0-3.6 1.1-5.1 1.1-1.6 0-2.9-1.1-4.1-2.7C4 24.4 2.1 18.4 4.2 14c1.1-2.6 3.8-4.4 6.7-4.4 1.9 0 3.6 1.1 5 1.1s3.6-1.4 5.8-1.3a6.5 6.5 0 0 1 4.8 2.4Z" transform="translate(1 -1)"/>')
 if(/^win/i.test(d.id))return svg('Microsoft Windows',
  '<path fill="#f35325" d="M3 3h12v12H3z"/><path fill="#81bc06" d="M17 3h12v12H17z"/><path fill="#059fe6" d="M3 17h12v12H3z"/><path fill="#ffba08" d="M17 17h12v12H17z"/>')
 if(d.id==='linux'||/linux/i.test(d.id))return svg('Linux',
  '<path fill="#1c2330" d="M15.6 1c5.6 0 6.3 4.5 6.6 9.1.4 4.3 6.9 7.9 5.6 14.3-1.5 5.2-8.3 5.7-12.1 5.3-6-.4-11.8-.7-11.8-7.1 0-4.4 5.3-8.4 5.7-12.4C9.8 5.5 10.3 1 15.6 1Z"/>'+
  '<g fill="white"><path d="M12.3 11h7.5c.7 4.4 5.2 7.9 4.5 12.2-.7 4-5.2 5.2-8.3 5.2-5.1 0-8.4-2.3-8.5-6.2 0-3 4.3-7.8 4.8-11.2Z"/><ellipse cx="13.3" cy="8.1" rx="2" ry="3"/><ellipse cx="18.5" cy="8.2" rx="2.2" ry="3"/></g>'+
  '<g fill="#151a23"><ellipse cx="13.9" cy="8.7" rx="1" ry="1.6"/><ellipse cx="18" cy="8.7" rx="1" ry="1.6"/></g>'+
  '<g fill="#ffbd27" stroke="#d68510" stroke-width=".6" stroke-linejoin="round"><path d="M11.2 11.5Q15.6 7 20.6 11.4Q16 16.4 11.2 11.5Z"/><path d="M2.5 24.3Q5 24 5.9 21.6Q7 20 8.8 22.5L13 28q1.8 4-4.2 2.3L1.2 28Z"/><path d="M29.7 23.5q-2.4.2-3.7-2.2-1.3-1.5-2.7.6l-3.8 6q-1.5 4.5 4.1 2.3l7.2-3.4Z"/></g>')
 return icon('monitor')
}
