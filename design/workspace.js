// The switcher uses object identity, not row numbers from a changing catalog.
// It only navigates. Approvals and task controls stay inside the original chat.
let workTargets=[],preferences={},night=null
function workDetail(h){
 return [hostName(h),h.host.backends.length>1?backendName(h.backend):'',projectName(h)].filter(Boolean).join(' · ')
}
function workRows(){
 const rows=[]
 for(const c of library){
  const state=localState(c)
  if(!state)continue
  rows.push({c,state,key:c.id,rank:c.run?1:c.pending||c.notice&&c.notice!=='已停止'?0:c.unread?2:3,
   current:localEntry()===c,title:chatTitle(c),time:c.updated||0,
   detail:'本机聊天',logo:icon('openai')})
 }
 for(const v of detachedDrafts)rows.push({v,state:v.uncertain?'待核对':'断线草稿',rank:v.uncertain?0:3,title:v.title,detail:v.detail,logo:icon('radio')})
 for(const saved of pendingRemoteWork()){
  rows.push({saved,state:'待重连',rank:saved.running?1:3,title:saved.title,current:offlineView?.view===saved.view,
   detail:saved.detail,logo:deviceLogo(saved)})
 }
 for(const d of hosts.values()){
  if(!d.session)continue
  for(const pane of Object.values(d.panes)){
   for(const h of conversations(pane)){
    if(!isPinned(h)||!h.device)continue
    const state=needsReply(h)?stateText(h):h.busy?'执行中':h.unread?'新回复':'草稿'
    rows.push({h,state,rank:needsReply(h)?0:h.busy?1:h.unread?2:3,
     current:selected===h,title:remoteTitle(h),time:h.changedAt||0,
     detail:workDetail(h),logo:deviceLogo(d)})
   }
  }
 }
 return rows.sort((a,b)=>a.rank-b.rank||Number(a.current)-Number(b.current)||b.time-a.time)
}
function refreshWork(){
 const rows=workRows()
 const others=rows.filter(r=>!r.current&&r.rank!==3)
 const n=others.length,urgent=others[0]?.rank===0
 const quick=$('#quickWork')
 if(quick){
  const count=n>99?'99+':String(n)
  const otherDraft=rows.some(r=>!r.current&&r.rank===3)
  const badge=n?'<b class="runCount'+(urgent?' waiting':'')+'">'+count+'</b>':''
  const show=remote||n||otherDraft||localEntry()?.messages?.length
  const html=show?btn('layers',badge,'work','circle switchWork',
   '切换对话'+(n?' · 另有 '+n+' 条'+(urgent?'，有待处理项':''):otherDraft?' · 另有草稿':' · 查找对话和项目')):''
  if(quick.dataset.key!==html){quick.innerHTML=html;quick.dataset.key=html}
 }
 const active=rows.filter(r=>r.rank!==3)
 const count=active.length?'<small>'+active.length+'</small>':''
 const teaser=btn('layers','<span>切换对话</span>'+count+icon('chevron-right'),'work',
   'switchCard'+(active.length?' hasActivity':'')+(active[0]?.rank===0?' attention':''),
   '切换对话'+(active.length?'，进行中或待查看 '+active.length+' 条':''))
 for(const el of document.querySelectorAll('#drawerWork,#deviceWork')){
  const card=el.id==='drawerWork'||rows.length?teaser:''
  if(el.dataset.key!==card){el.innerHTML=card;el.dataset.key=card}
 }
 if(!shade.hidden&&$('#workList'))renderWork(rows)
 if(!shade.hidden&&$('#chatList'))renderLibrary()
 if($('#wideWork'))$('#wideWork').textContent=String(n||'')
}
function showWork(focus=false){
 if(!remote)saveDraft(true)
 else if(selected?.view==='chat')selected.draft=$('.compose textarea').value
 const find=!offlineView&&(!remote||selected?.view==='chat')&&main.querySelector('.answer,.bubble')
 sheet('<section class="workSheet">'+toolTitle('切换对话')+
  '<label class="workSearch">'+icon('search')+'<input type="search" id="workSearch" autocomplete="off" aria-label="搜索对话、项目或设备" placeholder="搜索对话、项目或设备"></label>'+
  (find?btn('search','在当前对话中查找','findHere','findInWork'):'')+
  '<div id="workList"></div></section>')
 const search=$('#workSearch')
 // Keep the hit targets still when tapping a result blurs the search input.
 search.onfocus=()=>search.closest('.workSheet').classList.add('searching')
 search.oninput=()=>{renderWork(workRows());$('#workList').scrollTop=0}
 if(focus)search.focus()
 renderWork(workRows())
}
// Search only the on-device index and already loaded catalogs. Searching
// never fetches histories, opens a folder, or runs a task on a host.
function searchWork(rows,query){
 const terms=query.toLowerCase().split(/\s+/)
 const matches=(...values)=>{
  const label=values.join(' ').toLowerCase()
  return terms.every(t=>label.includes(t))
 }
 const active=new Set(rows.map(r=>r.c||r.h).filter(Boolean))
 const found=rows.filter(r=>matches(r.title,r.detail,r.state,r.c?.label,r.c?.draft,r.c?.model,r.h?.draft,r.h&&backendName(r.h.backend)))
 const projects=[],threads=[],chats=[]
 for(const c of library){
  if(active.has(c)||emptyDraft(c)||!matches(c.title,c.label,c.model,'GPT 聊天'))continue
  chats.push({c,title:chatTitle(c),current:localEntry()===c,detail:'本机聊天',
   state:'打开',rank:4,time:c.updated||0,logo:icon('openai')})
 }
 for(const d of hosts.values()){
  if(!d.session)continue
  for(const b of d.backends){
   const root=d.panes[b]
   if(!root?.device||!root.capabilities.parallel)continue
   const detail=hostName(d)+' · '+backendName(b),logo=deviceLogo(d)
   const names=new Map(root.projects.map(p=>[p.id,p.name]))
   const open=new Map(conversations(root).filter(v=>v.threadId).map(v=>[v.threadId,v]))
   for(const p of root.projects){
    if(!matches(p.name,detail))continue
    projects.push({root,projectId:p.id,title:p.name,detail,state:'新建对话',rank:5,logo})
   }
   for(const t of root.threads){
    const view=open.get(t.id),project=names.get(t.project)||'默认工作区'
    if(t.archived||active.has(view)||!matches(t.title,detail,project))continue
    threads.push({root,threadId:t.id,title:t.title||'未命名对话',detail:detail+' · '+project,
     current:selected===view,state:'打开',rank:6,time:t.updatedAt||0,logo})
   }
  }
 }
 const newest=(a,b)=>b.time-a.time
 return found.concat(chats.sort(newest),projects,threads.sort(newest))
}
// Fill an otherwise sparse switcher with destinations the user can open
// immediately. Never fetch histories or include an archived or stale session.
function nearbyWork(rows){
 if(rows.length>=4||offlineView)return []
 const recent=[]
 if(remote&&selected?.view==='chat'&&selected.capabilities.parallel){
  const root=catalogOf(selected)
  const skip=new Set(rows.filter(r=>r.h&&catalogOf(r.h)===root).map(r=>r.h.threadId))
  for(const thread of root.threads){
   if(thread.archived||!thread.id||thread.id===selected.threadId||skip.has(thread.id))continue
   const project=root.projects.find(p=>p.id===thread.project)
   recent.push({root,threadId:thread.id,title:thread.title||'未命名对话',rank:6,state:'打开',
    detail:project?.name||'默认工作区',logo:deviceLogo(root)})
   if(recent.length===4)break
  }
 }else if(!remote){
  for(const c of library){
   if(localEntry()===c||emptyDraft(c)||rows.some(r=>r.c===c))continue
   recent.push({c,title:chatTitle(c),detail:'本机聊天',rank:4,state:'打开',logo:icon('openai')})
   if(recent.length===4)break
  }
 }
 return recent
}
function renderWork(rows){
 const query=$('#workSearch').value.trim()
 const find=$('.findInWork')
 if(find)find.hidden=!query
 const recent=query?[]:nearbyWork(rows)
 if(query)rows=searchWork(rows,query)
 workTargets=[]
 function row(r){
  const i=workTargets.push(r)-1
  const title=esc(r.title.trim().slice(0,120)||'新对话')
  const state=r.current?'当前':r.state==='打开'?'':r.state
  const detail=r.rank===5?'项目 · '+r.detail:r.detail
  return btn('','<i class="deviceBadge">'+r.logo+'</i><span>'+title+'<small>'+esc(detail)+'</small></span>'+
   (state?'<b class="workState">'+esc(state)+'</b>':''),'goWork:'+i,'workRow rank'+r.rank+(r.v?' detachedRow':'')+(r.current?' chosen':''),
   title+' · '+esc(detail)+' · '+esc(state||'打开'))
 }
 let html=(query?rows.slice(0,60):rows).map(row).join('')
 if(recent.length)html+='<div class="shelfLabel">最近对话</div>'+recent.map(row).join('')
 if(query&&rows.length>60)html+='<p>共 '+rows.length+' 项，请补充关键词缩小范围。</p>'
 const list=$('#workList')
 const content=html||'<p>'+(query?'没有匹配的结果':'暂无其他对话')+'</p>'
 if(list._content!==content){list.innerHTML=content;list._content=content}
}
function goWork(i){
 const {c,h,v,saved,root,projectId,threadId}=workTargets[i]||{}
 if(saved)return pendingWorkSheet(saved)
 if(v)return detachedSheet(v)
 if(c&&library.includes(c))return navigate(false,library.indexOf(c))
 const dest=root||h
 if(!dest||hosts.get(dest.id)!==dest.host||!dest.session||dest.host.session!==dest.session||
    !dest.host.backends.includes(dest.backend)||h&&!conversations(h).includes(h))return showWork()
 const project=root?.projects.find(p=>p.id===projectId)
 const thread=root?.threads.find(t=>t.id===threadId&&!t.archived)
 if(root&&!project&&!thread)return showWork()
 if(!remote){leaveChat();active=-1;remote=true;phone?.connect()}
 dest.host.backend=dest.backend
 if(project)return newRemoteTask(root,project)
 if(thread)return openThread(root,thread)
 choose(h)
}
function updateRouteStatus(){
 const el=$('#routeStatus'),c=connInfo
 if(!el||!c)return
 const direct=c.channel==='direct'
 const label={direct:'加密直连',hotspot:'热点直连',relay:'自建中继',connecting:'连接中',offline:'离线'}[c.channel]
 el.textContent=(label||'')+(direct&&c.rttMs>0?' · '+Math.round(c.rttMs)+' ms':'')
 el.classList.toggle('fast',direct||c.channel==='hotspot')
}
function welcomeScreen(){
 return '<div class="empty welcome"><span>有什么可以帮你？</span></div>'
}
function initWorkspace(){
 Object.assign(icons,{
  layers:glyph('<path d="m12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5"/>'),
  ellipsis:glyph('<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>'),
  pin:glyph('<path d="m16 3 5 5m-12 5-6 7m11-15-5 5-4 1 8 8 1-4 5-5"/>'),
  trash:glyph('<path d="M3 6h18M6 6l1 15h10l1-15m-9 0V3h6v3m-5 4v7m4-7v7"/>'),
  info:glyph('<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.5"/>'),
  radio:glyph('<path d="M5 5a10 10 0 0 0 0 14m14 0a10 10 0 0 0 0-14M8 8a5.7 5.7 0 0 0 0 8m8 0a5.7 5.7 0 0 0 0-8"/><circle cx="12" cy="12" r="1.5"/>'),
  theme:glyph('<circle cx="12" cy="12" r="9"/><path fill="currentColor" d="M12 3v18a9 9 0 0 0 0-18Z"/>'),
  sun:glyph('<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1"/>'),
  moon:glyph('<path d="M20 15A9 9 0 0 1 9 4a9 9 0 1 0 11 11Z"/>'),
  down:glyph('<path d="M12 4v16m-7-7 7 7 7-7"/>'),
  minus:glyph('<path d="M5 12h14"/>'),
  star:glyph('<path d="m12 3 3 6 6 1-4.5 4.5 1 6L12 18l-5.5 2.5 1-6L3 10l6-1Z"/>')
 })
 try{preferences=JSON.parse(phone?.uiSettings?.()||'{}')||{}}catch{}
 night=matchMedia('(prefers-color-scheme: dark)')
 night.addEventListener('change',applyAppearance)
 applyAppearance()
 app.insertAdjacentHTML('afterbegin','<nav id="wideNav" aria-label="导航">'+
  btn('menu','','menu','circle','侧栏')+btn('square-pen','','new','circle','新聊天')+
  btn('monitor','','allDevices','circle','远程控制')+btn('layers','<b id="wideWork"></b>','work','circle','切换对话')+
  btn('theme','','appearance','circle','外观')+btn('server','','settings','circle','连接设置')+'</nav>')
}
function savePreferences(){
 phone?.setUiSettings?.(JSON.stringify(preferences))
}
function applyAppearance(){
 const dark=preferences.theme==='dark'||(!preferences.theme||preferences.theme==='system')&&
  (phone?.nightMode?phone.nightMode():night.matches)
 app.classList.toggle('dark',dark)
 document.documentElement.classList.toggle('isDark',dark)
 app.dataset.size=preferences.size||'standard'
 phone?.styleSystemBars?.(dark)
}
function appearance(action){
 if(action!=='appearance'){
  const [k,v]=action.split(':')
  preferences[k]=v;savePreferences()
  const follow=nearBottom()
  applyAppearance()
  if(follow)main.scrollTop=main.scrollHeight
 }
 function choices(key,options,def){
  return '<div class="appearanceChoices">'+options.map(([id,t,i])=>
   '<button aria-pressed="'+((preferences[key]||def)===id)+'" data-a="'+key+':'+id+'">'+icon(i)+t+'</button>').join('')+'</div>'
 }
 sheet('<section class="appearance">'+toolTitle('外观')+'<div class="shelfLabel">主题</div>'+
  choices('theme',[['system','跟随系统','theme'],['light','浅色','sun'],['dark','深色','moon']],'system')+
  '<div class="shelfLabel">消息字号</div>'+choices('size',[['standard','标准'],['large','大'],['larger','特大']],'standard')+
  '<div class="sample">中文、English 和 123 的阅读效果。</div></section>')
}
function keyboardAction(e){
 if(e.key==='Escape'){back();return}
 if(e.isComposing||e.keyCode===229)return
 if(!shade.hidden){
  if(photoZoom&&aside.classList.contains('imagePreview')&&['ArrowLeft','ArrowRight'].includes(e.key)){
   e.preventDefault()
   return zoomPhoto(e.key==='ArrowLeft'?'prevPhoto':'nextPhoto')
  }
  if(e.key==='Enter'&&e.target.id==='workSearch'&&e.target.value.trim())
   ($('#workList .workRow')||$('.findInWork'))?.click()
  if(e.key==='Enter'&&e.target.id==='chatName')$('[data-a^="renameChat:"]')?.click()
  return
 }
 if((e.ctrlKey||e.metaKey)&&!e.altKey){
  if(e.key.toLowerCase()==='f'&&!offlineView&&main.querySelector('.answer,.bubble')){
   e.preventDefault();return findInChat($('#readerFind input')?.value||'',true)
  }
  if(e.key.toLowerCase()==='k'){e.preventDefault();return showWork(true)}
  if(e.key==='Enter'&&e.target===$('.compose textarea')){e.preventDefault();send()}
 }
}
// Settings is the only sheet from which the user can request a restart.
// An automatic switch also needs a quiet, empty home screen.
let lastUpdateInteraction=-Infinity
for(const event of ['pointerdown','keydown','input','wheel','touchmove']){
 document.addEventListener(event,()=>{lastUpdateInteraction=performance.now()},{capture:true,passive:true})
}
function canApplyUpdate(manual){
 if(document.hidden||audio||photoProcessing||photo||chatRuns.size||offlineView||
    resumeViews.size||detachedDrafts.length||gptPending||libraryError||$('.compose textarea')?.value)return false
 // A saved draft in an older local chat survives an explicit update.
 if(library.some(c=>c.dirty||c.run||c.pending||c.queued?.length||(!manual||!c.persisted)&&(c.hasPhoto||c.draft)))return false
 for(const d of hosts.values()){
  for(const p of Object.values(d.panes)){
   if(conversations(p).some(h=>h.busy||h.processingPhoto||hasDraft(h)||needsReply(h)))return false
  }
 }
 if(manual){
  return !!(!shade.hidden&&$('#release')&&$('#url')?.value===config.url&&
   !$('#api')?.value&&!$('#token')?.value&&!!$('#protocol')?.selectedIndex===!!config.legacy)
 }
 return shade.hidden&&!remote&&active<0&&!$('#readerFind')&&document.activeElement!==$('.compose textarea')
}
function canAutoInstall(){
 return canApplyUpdate(false)&&performance.now()-lastUpdateInteraction>=8000
}
