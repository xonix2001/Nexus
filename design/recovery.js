// Remote drafts never go to the GPT history store. A disconnected view can
// remain readable, but it no longer has any route capable of writing.
let offlineView=null
const detachedDrafts=[]
function pendingRemoteWork(){
 const rows=[]
 for(const [id,saved] of resumeViews){
  for(const [backend,data] of Object.entries(saved.panes)){
   for(const view of data.views||[data]){
    const running=!!(view.busy||view.wasBusy)
    if(!running&&!view.queued?.length&&!view.draft&&!view.photo&&!view.goalDraft&&!view.pickedSkills?.length)continue
    const task=view.sending||view.task?.findLast(m=>m.role==='user')
    const title=view.title||task?.text||view.draft||view.goalDraft||view.goal?.objective||
     (view.photo?'图片草稿':view.pickedSkills?.[0]?.name||'远程任务')
    rows.push({view,id,backend,saved,running,title,
     detail:[hostName({id}),backendName(backend),view.projectName].filter(Boolean).join(' · ')})
   }
  }
 }
 return rows
}
function wantsRemote(){
 return remote||pendingRemoteWork().some(r=>r.running)
}
function pendingWorkSheet(row){
 if(resumeViews.get(row.id)!==row.saved)return showWork()
 sheet('<section class="detached" id="pendingWork">'+toolTitle('等待重连')+
  '<small>'+esc(row.detail)+'</small><p>'+esc(row.title.slice(0,180))+'</p>'+
  '<p>恢复连接后会重新读取主机状态，不会重发原任务。</p>'+
  (row.view.draft?'<div class="savedText">'+esc(row.view.draft)+'</div>'+btn('copy','复制草稿','copy'):'')+
  btn('refresh','重新连接','connect','solid')+'</section>')
}
function offlineStatus(text){
 const status=$('#toolStatus .offlineStatus span')
 if(status)status.textContent=text
}
function saveHost(d){
 if(!d.session||!hostReady(d))return
 const old=resumeViews.get(d.id)
 const panes=old?.session===d.session?old.panes:{}
 for(const [b,h] of Object.entries(d.panes)){
  if(!h.device)continue
  if(h.capabilities.parallel){panes[b]=saveConversations(h);continue}
  const {session,view,open,closed,expanded,threadId,project,title,cwd,model,currentModel,effort,draft,archived}=h
  const sending=h.busy&&h.operation==='send'?h.task.findLast(m=>m.role==='user'):null
  panes[b]={session,view,open,closed,expanded,threadId,project,title,cwd,model,currentModel,effort,draft,archived,
   photo:h.photo,pickedSkills:h.pickedSkills,sending,submission:h.submission,
   mode:h.mode,modes:h.modes,goal:h.goal,goalDraft:h.goalDraft,goalBudget:h.goalBudget,blocked:h.blocked,wasBusy:h.busy}
 }
 const current=selected?.host===d||offlineView?.id===d.id
 resumeViews.set(d.id,{session:d.session,backend:current&&offlineView?offlineView.backend:d.backend,focus:current,panes})
}
function freezeRemote(){
 const h=selected
 rememberView(h,true)
 for(const d of hosts.values())saveHost(d)
 if(!remote||!h?.catalog||h.view!=='chat')return
 const view=resumeViews.get(h.id)?.panes[h.backend]?.views?.find(v=>v.key===h.key)
 if(!view)return
 closeFind()
 offlineView={id:h.id,session:h.session,backend:h.backend,view,project:projectName(h)}
 if(audio)silence()
 shade.hidden=true
 selected=null
 app.classList.add('disconnected')
 $('header').innerHTML=btn('arrow-left','','offlineBack','circle','返回设备')+
  '<div class="offlineTitle">'+esc(hostName(h))+'<small>'+esc(projectName(h))+'</small></div>'+
  '<div id="quickWork"></div>'
 $('footer').hidden=h.archived
 $('#toolStatus').innerHTML='<div class="offlineStatus" role="status">'+icon('radio')+'<span>正在重连，可继续写草稿</span>'+btn('refresh','','connect','circle','重新连接')+'</div>'
 $('#tools').innerHTML=''
 const input=$('.compose textarea')
 input.placeholder='连接恢复后可手动发送'
 input.setAttribute('aria-label','离线草稿')
 main.querySelectorAll('button:not([data-a=copy],[data-a=copyCode])').forEach(el=>el.disabled=true)
 updateJump()
}
function leaveOffline(){
 if(!offlineView)return
 const saved=resumeViews.get(offlineView.id)
 if(saved)saved.focus=false
 app.classList.remove('disconnected')
 offlineView=null
}
function forgetRemote(){
 clearTimeout(connectionHint);lastDevices=[];failures=0
 leaveOffline()
 resumeViews.clear();detachedDrafts.length=0;workTargets=[]
 hosts.clear();connected=false;selected=null
 clearTimeout(reconnect);reconnect=null
 refreshWork()
}
function detachHost(id,onlyBackend){
 const saved=resumeViews.get(id)
 if(!saved)return
 for(const [backend,data] of Object.entries(saved.panes)){
  if(onlyBackend&&onlyBackend!==backend)continue
  for(const v of data.views||[data]){
   const detail=[hostName({id}),backendName(backend),v.projectName||'上次连接'].join(' · ')
   for(const q of v.queued||[])detachedDrafts.push({text:q.text,title:q.text,detail,uncertain:!!(q.steering||q.uncertain)})
   const prior=v.sending||(v.busy&&v.operation==='send'&&v.task?.findLast(m=>m.role==='user'))
   if(prior){
    const text=[...(prior.skills||[]).map(s=>'$'+s.name),prior.text].filter(Boolean).join('\n')
    if(text||prior.image)detachedDrafts.push({text,photo:prior.image,title:text||'图片任务',detail,uncertain:true})
   }
   const text=[...(v.pickedSkills||[]).map(s=>'$'+s.name),v.draft,v.goalDraft].filter(Boolean).join('\n')
   if(text||v.photo)detachedDrafts.push({text,photo:v.photo,title:v.title||text||'照片草稿',detail})
  }
  delete saved.panes[backend]
 }
 if(!Object.keys(saved.panes).length)resumeViews.delete(id)
 if(offlineView?.id===id&&(!onlyBackend||offlineView.backend===onlyBackend)){leaveOffline();draw()}
 refreshWork()
}
function checkSavedPanes(root){
 const saved=resumeViews.get(root.id)
 if(!saved||saved.session!==root.session)return
 // A restarted backend can disappear or lose support for parallel views.
 // Never restore the old view into a different protocol or wait forever.
 for(const [b,data] of Object.entries(saved.panes)){
  if(!root.host.backends.includes(b)||b===root.backend&&!!data.views!==!!root.capabilities.parallel)
   detachHost(root.id,b)
 }
}
function detachedSheet(v){
 const i=detachedDrafts.indexOf(v)
 if(i<0)return showWork()
 sheet('<div class="detached">'+toolTitle(v.uncertain?'发送状态待确认':'断线草稿')+'<small>'+esc(v.detail)+'</small>'+
  '<p>'+(v.uncertain?'这条任务可能已在主机上执行。请先检查原对话，避免重复提交。':'主机连接已变更。请核对项目后再使用这份草稿。')+'</p>'+
  (v.photo?photoChips(v.photo,false):'')+
  (v.text?'<div class="savedText">'+esc(v.text)+'</div>'+btn('copy','复制草稿','copy'):'')+
  btn('','关闭','cancel','solid')+btn('','移除这份草稿','dropDraft:'+i,'dangerText')+'</div>')
}
// A path change need not tear down an authenticated workspace. While a
// task is quiet, ask only its owning host about this phone's submission.
function remoteProgress(h,now=Date.now()){
 if(h.statusRequest&&now-h.statusAt>6000)return '正在确认连接'
 if(Number.isInteger(h.uploadPercent))return '主机上传上下文 · '+h.uploadPercent+'%'
 if(h.received)return '主机已收到，等待回复'
 return now-h.changedAt>5000?'正在确认送达':'正在发送'
}
function checkRuns(recover=false){
 let running=false
 const now=Date.now()
 for(const d of hosts.values())for(const pane of Object.values(d.panes)){
  if(recover&&d.session&&!pane.device&&pane.syncing){
   pane.batch=null
   requestCatalog(pane)
  }
  for(const h of conversations(pane)){
   if(!h.busy){
    if(recover&&h===selected&&h.threadId&&(h.reading||h.checking)){
     h.chunk='';h.readAt=now
     const options=h.checking?{version:h.historyVersion}:{cursor:h.olderLoading?h.cursor:null}
     route(h,{op:'history',threadId:h.threadId,...options})
    }
    continue
   }
   running=true
   if(!h.capabilities.runStatus||!h.submission){
    if(recover)return resyncHosts()
    continue
   }
   // A late reply still belongs to this request until its timeout. Only
   // an explicit path change requires an immediate new snapshot.
   if(!recover&&h.statusRequest&&now-h.statusAt<12000)continue
   const delay=Number.isInteger(h.uploadPercent)?3000:!h.received||!h.statusAt?5000:15000
   if(!recover&&now-Math.max(h.lastSignal||0,h.statusAt||0)<delay)continue
   h.recoverRun=!!(recover||h.recoverRun||!h.received)
   h.statusAt=now;h.statusRequest=++nextToolRequest
   routeControl(h,{op:'runStatus',recover:h.recoverRun,request:h.statusRequest})
  }
 }
 if(!running&&!recover&&!chatRuns.size&&connInfo?.channel==='relay'&&connInfo.stableRelay&&!connInfo.relayOnly&&!connInfo.probing)
  phone?.checkDirect?.()
}
function receiveRunStatus(h,p){
 if(!h.busy||h.submission!==p.submission||h.statusRequest!==p.request)return
 h.statusRequest=null
 if(p.unknown)return resyncHosts()
 h.received=true;h.lastSignal=Date.now()
 h.uploadPercent=p.uploadPercent
 if(!p.last)return
 const root=catalogOf(h),thread=root.threads.find(t=>t.id===p.threadId)
 applyRunSnapshot(root,h,p,thread,selected===h&&!document.hidden)
 if(selected===h){messages(true);tools();updateHeader()}
 refreshRunBadges(h)
}
function resyncHosts(){
 if(!connected||!hosts.size)return
 // Keep the authenticated websocket. Re-read only the snapshot and catalogs,
 // never the last operation. No new prompt is generated by this path.
 const devices=Array.from(hosts.values(),d=>({id:d.id,session:d.session}))
 const hadSelection=!!selected
 freezeRemote()
 hosts.clear();selected=null
 if(hadSelection&&!offlineView&&remote)draw()
 onRemote({type:'devices',devices})
}
function catalogHealth(){
 if(document.hidden||!connected)return
 let changed=false
 for(const d of hosts.values())for(const h of Object.values(d.panes)){
  if(h.syncing&&Date.now()-h.syncAt>22000){
   h.syncing=false;h.batch=null
   if(!h.device){
    h.catalogError='读取超时';changed=true
    if(offlineView?.id===h.id&&offlineView.backend===h.backend)offlineStatus('尚未收到主机状态，可点右上角重连')
   }
  }
 }
 if(changed&&!offlineView)deviceList()
}
function historyFailure(h,message){
 h.chunk=''
 const background=h.checking,older=h.olderLoading
 h.reading=h.checking=h.olderLoading=false
 h.failedReads=(h.failedReads||0)+1
 h.retryReadAt=Date.now()+Math.min(60000,3000*2**Math.min(5,h.failedReads))
 if(!background&&!older)h.readError=message
 if(selected!==h||h.view!=='chat')return
 if(older){h.olderError=message;messages(true)}
 else if(!background)messages(true)
 else if(h.failedReads===1)toast('历史同步暂不可用，已保留当前内容')
 if(h.wantOlder&&h.cursor)readHistory(h,true)
}
function readOlderButton(h){
 if(h.olderLoading)return '<button disabled class="olderLink">正在加载更早消息…</button>'
 if(h.cursor)return btn('',h.olderError?'加载失败，点此重试':'加载更早消息','older','olderLink')
 return ''
}
