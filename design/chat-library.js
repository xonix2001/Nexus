// Only the currently displayed conversation binds to the composer. Each stream
// keeps its own record even if the user opens a different chat or a host.
const library=[],chats=[],chatRuns=new Map()
let active=-1,stream=null,busy=false,photo='',libraryError=false
let nextChatId=Date.now()*1000,searchTimer,confirmRemoval=null
const localEntry=()=>!remote&&active>=0?library[active]:null
const chatTitle=c=>c.title||c.label||c.draft?.trim().slice(0,80)||(c.hasPhoto?'照片':'新对话')
const emptyDraft=c=>!c.label&&!c.title&&!c.draft?.trim()&&!c.hasPhoto&&!c.queued?.length&&!c.pending&&!c.run&&!c.notice&&!c.messages?.length
function loadLibrary(){
 try{
  if(phone?.chatIndex){
   const rows=JSON.parse(phone.chatIndex())
   if(!Array.isArray(rows))throw Error()
   for(const meta of rows){
    if(!meta?.id)throw Error()
    if(Number.isSafeInteger(+meta.id))nextChatId=Math.max(nextChatId,+meta.id)
    if(emptyDraft(meta))continue
    meta.persisted=true
    if(meta.queued?.length)meta.queuePaused=true
    library.push(meta);chats.push(null)
   }
  }else{
   for(const messages of JSON.parse(phone?.history?.()||'[]')){
    library.push({id:String(++nextChatId),label:messages[0]?.text||'照片'})
    chats.push(messages)
   }
  }
 }catch{libraryError=true}
}
function createEntry(){
 const c={id:String(++nextChatId),draft:'',updated:Date.now(),messages:[],model:config.model,effort:config.effort}
 library.push(c);active=chats.push(c.messages)-1
 return c
}
function storeEntry(c,body=false){
 if(!c||c.deleted)return true
 clearTimeout(c.draftTimer)
 body=body||!!c.bodyDirty
 if(!phone?.saveChat){
  if(body&&phone?.store)phone.store(JSON.stringify(chats))
  c.dirty=false
  return true
 }
 const {id,title,label,pinned,updated,draft,effort,model,unread,notice,hasPhoto,pending,runId}=c
 try{
  if(emptyDraft(c)){
   if(c.persisted&&!phone.deleteChat(id))throw Error()
   c.persisted=false
  }else{
   const meta=JSON.stringify({id,title,label,pinned,updated,draft,effort,model,unread,notice,hasPhoto,pending,runId,queued:c.queued})
   const saved=phone.saveChat(meta,body?JSON.stringify(c.messages):'-',c.photoChanged?(Array.isArray(c.photo)?JSON.stringify(c.photo):c.photo||''):'-')
   if(!saved)throw Error()
   c.persisted=true
  }
  c.photoChanged=c.bodyDirty=c.dirty=false
  return true
 }catch{
  c.dirty=true;c.bodyDirty=body
  toast('本机保存失败，请检查可用空间')
  return false
 }
}
function loadEntry(c){
 if(!c)return true
 const i=library.indexOf(c)
 try{
  if(!chats[i]){
   const json=phone.readChat(c.id,false)
   if(json==null)throw Error()
   const body=JSON.parse(json||'[]')
   if(!Array.isArray(body))throw Error()
   chats[i]=body
  }
  c.messages=chats[i]
  if(c.hasPhoto&&c.photo==null){
   c.photo=phone.readChat(c.id,true)
   if(!c.photo)throw Error()
   if(c.photo.startsWith('['))c.photo=JSON.parse(c.photo)
  }
  if(c.pending&&!c.run){
   // A process restart cannot prove whether the request ran. Restore the
   // prompt for review and never silently post it a second time.
   const rows=c.messages
   const partial=phone?.readPartial?phone.readPartial(c.id):''
   if(partial==null)throw Error()
   if(rows.at(-1)?.role==='assistant'&&partial)rows.at(-1).text=partial
   if(rows.at(-1)?.role==='assistant'&&!rows.at(-1).text)rows.pop()
   if(rows.at(-1)?.role==='user'){
    recoverPrompt(c,rows.pop())
    c.notice='上次回复中断，已保留提问。请检查后再发送。'
   }else c.notice='上次回复中断，已保留部分内容。没有自动重发。'
   c.pending=false;delete c.runId
   storeEntry(c,true)
  }
  return true
 }catch{toast('读取这条对话失败，原记录已保留');return false}
}
function trimLoadedChats(){
 if(!phone?.readChat)return
 const idle=library.filter(c=>c!==localEntry()&&c.persisted&&c.messages&&!c.run&&!c.dirty)
 idle.sort((a,b)=>(b.used||0)-(a.used||0))
 for(const c of idle.slice(3)){
  chats[library.indexOf(c)]=null
  delete c.messages;delete c.photo
 }
}
function recoverPrompt(c,prior){
 // A second set of photos may already be in the composer when a request
 // fails. Keep it as a separate draft instead of silently overwriting it.
 if(prior.image&&c.hasPhoto&&c.photo){
  const other={id:String(++nextChatId),model:c.model,effort:c.effort,draft:c.draft,photo:c.photo,
   hasPhoto:true,photoChanged:true,messages:[],updated:Date.now()}
  library.push(other);chats.push(other.messages)
  storeEntry(other)
  c.draft=''
 }
 c.draft=[prior.text,c.draft].filter(Boolean).join('\n')
 if(prior.image){c.photo=prior.image;c.photoChanged=true;c.hasPhoto=true}
}
function saveDraft(immediate=false){
 if(remote)return
 let c=localEntry()
 const text=$('.compose textarea')?.value||''
 if(!c&&(text.trim()||photo))c=createEntry()
 if(!c)return
 if((c.draft||'')!==text||(c.photo||'')!==photo){
  if((c.photo||'')!==photo)c.photoChanged=true
  c.draft=text;c.photo=photo;c.hasPhoto=!!photo
  c.updated=Date.now();c.dirty=true
 }
 c.effort=config.effort;c.model=config.model
 if(!c.dirty)return
 clearTimeout(c.draftTimer)
 if(immediate)storeEntry(c)
 else c.draftTimer=setTimeout(()=>{if(c.dirty)storeEntry(c)},350)
}
function leaveChat(){
 if(remote)return
 saveDraft(true)
 const c=localEntry()
 if(c){
  c.scroll=nearBottom()?null:main.scrollTop
  if(c.run){flushText(c.run);if(c.run.ended)finishChat(c.run)}
  if(!c.dirty&&emptyDraft(c)&&c===library.at(-1)){library.pop();chats.pop();active=-1}
 }
 stream=null;busy=false;photo=''
}
function enterChat(i){
 const c=library[i]
 active=c?i:-1
 if(c){
  c.used=performance.now()
  if(c.unread){c.unread=false;storeEntry(c)}
  if(c.model&&models.some(m=>m.id===c.model))config.model=c.model
 }
 config.effort=chooseEffort(efforts(),c?.effort||c?.messages?.findLast(m=>m.role==='user')?.effort)
 stream=c?.run||null;busy=!!stream;photo=c?.photo||''
 draw()
 if(c){
  restoreComposer(c)
  if(c.scroll!=null)main.scrollTop=c.scroll
 }
 trimLoadedChats()
}
function restoreComposer(c){
 const input=$('.compose textarea')
 input.value=c.draft||''
 input.dispatchEvent(new Event('input',{bubbles:true}))
}
function localNotice(){
 const msg=localEntry()?.notice
 return msg?'<div class="chatNotice" role="status">'+icon('info')+'<span>'+esc(msg)+'</span>'+btn('close','','dismissNotice','circle','关闭提示')+'</div>':''
}
function localState(c){
 return c.run?'回复中':c.pending?'回复中断':c.notice&&c.notice!=='已停止'?'需查看':c.unread?'新回复':c.queued?.length?'排队已暂停':c.draft||c.hasPhoto?'草稿':''
}
function shortTime(ms){
 if(!ms)return ''
 const t=new Date(ms),now=new Date()
 return now.toDateString()===t.toDateString()?t.toTimeString().slice(0,5):
  (t.getFullYear()===now.getFullYear()?'':t.getFullYear()+'/')+(t.getMonth()+1)+'/'+t.getDate()
}
function renderLibrary(){
 const el=$('#chatList')
 if(!el)return
 const q=$('#searchChats').value.trim().toLowerCase()
 let matches=new Set(),searchError=false
 if(q&&phone?.searchChats){
  try{
   const result=JSON.parse(phone.searchChats(q))
   if(!Array.isArray(result))throw Error()
   matches=new Set(result)
  }catch{searchError=true}
 }
 const rows=library.map((c,i)=>({c,i})).filter(({c,i})=>{
  if(emptyDraft(c))return false
  return !q||[c.title,c.label,c.draft].some(s=>s?.toLowerCase().includes(q))||matches.has(c.id)||
   chats[i]?.some(m=>m.text?.toLowerCase().includes(q))
 }).sort((a,b)=>Number(!!b.c.pinned)-Number(!!a.c.pinned)||(b.c.updated||0)-(a.c.updated||0)||b.i-a.i)
 let html='',group=''
 for(const {c,i} of rows){
  const heading=c.pinned?'置顶':'最近聊天'
  if(group!==heading){group=heading;html+='<div class="shelfLabel">'+group+'</div>'}
  const state=localState(c),label=esc(chatTitle(c).slice(0,100))
  const status=state?'<small class="'+(c.run?'running':c.unread?'unread':'')+'">'+state+'</small>':
   c.updated?'<small class="stamp">'+shortTime(c.updated)+'</small>':''
  html+='<div class="libraryRow'+(localEntry()===c?' chosen':'')+'">'+
   btn('','<span>'+label+'</span>'+status,'chat'+i,'',label+(state?' · '+state:''))+
   btn('ellipsis','','editChat:'+i,'circle','管理对话 · '+label)+'</div>'
 }
 el.innerHTML=(libraryError?'<small class="drawerHint">历史记录读取失败，原数据仍保留在本机。</small>':'')+
  (searchError?'<small class="drawerHint">暂时只能查找标题和已打开的对话。</small>':'')+
  (html||'<small class="drawerHint">'+(q?'没有匹配的聊天':'聊天记录会保存在这台设备上')+'</small>')
}
function menu(){
 saveDraft(true)
 sheet('<div class="drawerHead"><strong>Nexus</strong>'+btn('search','','search','circle','搜索聊天')+'</div>'+
  '<input id="searchChats" type="search" hidden aria-label="搜索聊天" placeholder="搜索标题和聊天内容">'+
  '<nav><div id="drawerStart">'+item('square-pen','新聊天','new')+item('monitor','远程控制','remote','','chevron-right')+
  '<div id="drawerWork"></div><div class="qSlot">'+quotaMini()+'</div></div><section id="chatList"></section></nav>'+
  '<div class="drawerSettings">'+item('server','连接设置','settings')+btn('theme','','appearance','circle','外观')+'</div>','drawer')
 refreshWork();syncGptSnapshot()
 $('#searchChats').oninput=e=>{
  $('#drawerStart').hidden=!!e.target.value.trim()
  clearTimeout(searchTimer);searchTimer=setTimeout(renderLibrary,120)
 }
}
function manageChat(i,remove=false){
 const c=library[i]
 if(!c)return
 const label=esc(chatTitle(c).slice(0,100))
 confirmRemoval=remove?c:null
 if(remove){
  return sheet('<section class="manageChat"><h2>删除这条聊天？</h2><p>'+label+'</p><small>将删除本机上的消息、草稿和照片，无法恢复。</small>'+
   '<div class="row">'+btn('','取消','editChat:'+i)+btn('','确认删除','deleteChat:'+i,'danger')+'</div></section>')
 }
 sheet('<section class="manageChat">'+toolTitle('管理聊天')+
  '<label>聊天名称<input id="chatName" maxlength="80" autocomplete="off" value="'+esc(c.title||'')+'" placeholder="'+label+'"></label>'+
  btn('','保存名称','renameChat:'+i,'solid')+
  btn('pin',c.pinned?'取消置顶':'置顶聊天','pinChat:'+i)+
  (c.run?'<small>回复结束后可以删除聊天</small>':btn('trash','删除聊天','askDelete:'+i,'dangerText'))+'</section>')
}
function libraryAction(action){
 const [a,n]=action.split(':'),i=Number(n),c=library[i]
 if(!c)return
 if(a==='editChat'||a==='askDelete')return manageChat(i,a==='askDelete')
 if(a==='deleteChat'){
  if(c.run||confirmRemoval!==c||!$('.manageChat .danger'))return
  confirmRemoval=null
  if(c.persisted&&phone?.deleteChat&&!phone.deleteChat(c.id))return toast('删除失败，记录已保留')
  c.deleted=true;clearTimeout(c.draftTimer)
  const current=active===i
  library.splice(i,1);chats.splice(i,1)
  if(!phone?.saveChat)phone?.store?.(JSON.stringify(chats))
  if(active>i)active--
  if(current)enterChat(-1)
 }else{
  if(a==='renameChat')c.title=$('#chatName').value.trim()
  if(a==='pinChat')c.pinned=!c.pinned
  storeEntry(c)
 }
 menu()
}
function flushLibrary(){
 saveDraft(true)
 for(const s of chatRuns.values())checkpointChat(s)
 for(const c of library)if(c.dirty&&c!==localEntry())storeEntry(c)
}
document.addEventListener('visibilitychange',()=>{
 if(document.hidden)return flushLibrary()
 const c=localEntry()
 if(c?.unread){c.unread=false;storeEntry(c);refreshWork()}
})
window.addEventListener('pagehide',flushLibrary)
