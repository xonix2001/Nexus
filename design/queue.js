// Follow-ups belong to one chat. Only successful completion of the preceding
// request drains its queue. A snapshot or a reconnect is never a send trigger.
function queueOwner(){return remote?selected:localEntry()}
function canQueue(){
 return remote?selected?.busy&&selected.capabilities.parallel&&selected.operation==='send':busy&&!!phone?.startChat
}
function queueBar(c){
 if(!c?.queued?.length)return ''
 const running=c.busy||c.run,waiting=c.queued.some(q=>q.steering)
 const canSteer=remote&&running&&c.backend==='codex'&&c.capabilities.steer&&c.threadId&&!needsReply(c)&&!waiting
 const rows=c.queued.map((q,i)=>{
  const action=(name,title,label=title)=>btn('',title,'queue.'+name+':'+q.id,'',label)
  const status=q.uncertain?'请核对':q.steering?'引导中':!running||c.queuePaused?'已暂停':'排队中'
  const controls=q.steering?'':(!q.uncertain?(!running?action('send','发送','发送这条并继续排队'):
    (i?action('first','置顶'):'')+(canSteer?action('steer','引导','立即引导当前任务') :'')):'')+
    btn('close','','queue.remove:'+q.id,'','移除排队消息')
  return '<div class="queuedRow"><small>'+status+'</small>'+
   action('edit','<span>'+esc(q.text)+'</span>','移回输入框')+controls+'</div>'
 }).join('')
 return '<div class="queuedList" aria-label="等待发送">'+rows+'</div>'
}
function enqueueText(text){
 const c=queueOwner(),input=$('.compose textarea')
 if(!canQueue()||!text||offlineView)return
 if((remote?c.photo||c.pickedSkills.length:photo)||photoProcessing===input)return toast('排队仅支持文字，请先移除附件或技能')
 if(remote&&text.startsWith('/'))return toast('工具命令请在当前任务完成后使用')
 const queue=c.queued??=[]
 if(queue.length>=10||text.length>32000||queue.reduce((n,q)=>n+q.text.length,text.length)>64000)
  return toast('队列最多 10 条，每条最多 32000 字，合计最多 64000 字')
 if(!queue.length)c.queuePaused=false
 else if(c.queuePaused)return toast('队列已暂停，请先处理保留的消息')
 const q={id:++nextSubmission,text,model:remote?c.model:config.model,effort:remote?c.effort:config.effort}
 if(remote)q.mode=c.mode
 queue.push(q)
 c.draft=''
 if(!remote&&!storeEntry(c)){
  queue.pop();c.draft=input.value;return
 }
 input.value='';fitComposer(input)
 tools();refreshWork()
}
function queueAction(action){
 const c=queueOwner(),[op,id]=action.slice(6).split(':')
 const queue=c?.queued,i=queue?.findIndex(q=>String(q.id)===id)
 if(offlineView||!(i>=0)||queue[i].steering)return
 const q=queue[i]
 if(op==='steer'){
  if(!remote||c.backend!=='codex'||!c.busy||!c.threadId||!c.submission||!c.capabilities.steer||
     needsReply(c)||queue.some(v=>v.steering)||q.uncertain)return
  q.steering=++nextToolRequest
  const request=q.steering
  routeControl(c,{op:'steer',request,text:q.text})
  setTimeout(()=>{
   if(q.steering!==request||!queue.includes(q))return
   delete q.steering;q.uncertain=true;c.queuePaused=true
   if(selected===c)tools()
  },15000)
 }else if(op==='send'){
  if(c.busy||c.run||q.uncertain)return
  if(remote&&(c.blocked||!c.threadId||!connected||c.reading||c.olderLoading))
   return toast('请先恢复原会话，或点消息移回输入框')
  if(!remote&&(c.dirty||chatRuns.size>=4))return toast('请先保存草稿或等待其他对话结束')
  c.queuePaused=false
  return dispatchQueued(c,remote,i)
 }else if(op==='first'){
  queue.unshift(queue.splice(i,1)[0])
 }else if(op==='remove'||op==='edit'){
  const input=$('.compose textarea')
  if(op==='edit'&&input.value)return toast('请先处理输入框中的草稿')
  queue.splice(i,1)
  if(op==='edit'){
   input.value=q.text
   input.dispatchEvent(new Event('input',{bubbles:true}));input.focus()
  }
 }
 if(!remote)storeEntry(c)
 tools();refreshWork()
}
function dispatchQueued(c,isRemote,index=0){
 const queue=c.queued,q=queue?.[index]
 if(!q||q.steering||q.uncertain||c.queuePaused||c.run||c.busy)return
 if(isRemote){
  if(!connected||!c.threadId||c.archived||c.blocked||c.reading||c.olderLoading||
    hosts.get(c.id)!==c.host||c.host.session!==c.session||!conversations(c).includes(c))return
  queue.splice(index,1)
  launchRemote(c,q.text,undefined,[],false,q)
  if(selected===c){messages(true);tools()}
  refreshRunBadges(c)
 }else{
  if(c.deleted||c.dirty||!c.messages||chatRuns.size>=4||!phone?.startChat||!q.model)return
  queue.splice(index,1)
  startChat(q.text,c,q)
 }
}
function settleSteer(h,p){
 const q=h.queued?.find(q=>q.steering&&q.steering===p.request)
 if(!q)return
 delete q.steering;delete q.uncertain
 if(p.accepted){
  h.queued.splice(h.queued.indexOf(q),1)
  const user=h.task[h.turnStart]
  if(user?.role==='user')user.text+='\n\n补充引导 · '+q.text
 }else{
  h.queuePaused=true
  h.toolNotice='引导未被接收，消息已保留'
 }
 if(h===selected){messages(true);tools()}
 refreshRunBadges(h)
}
function pauseQueue(c,confirmed=[]){
 if(!c.queued?.length)return
 c.queuePaused=true
 c.queued=c.queued.filter(q=>{
  if(!q.steering)return true
  if(confirmed.includes(q.steering))return false
  delete q.steering;q.uncertain=true
  return true
 })
}
