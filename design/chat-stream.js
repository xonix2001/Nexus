// Each run owns its parser, timeouts, pending text and message. Offscreen runs
// update the data only. Switching tabs never redirects an event to a new chat.
function startChat(text,target=null,settings=config){
 if(chatRuns.size>=(phone.startChat?4:1))return toast(phone.startChat?'已有 4 条对话在回复，请等其中一条完成':'请等上一条回复完成')
 if(!settings.model||(!target&&loadingModels&&!models.length)){silence();return loadingModels?showModels():loadModels()}
 const input=$('.compose textarea'),c=target||localEntry()||createEntry(),list=c.messages
 const visible=c===localEntry()
 const prior={role:'user',text,image:target?undefined:photo||undefined,effort:settings.effort}
 list.push(prior)
 const payload=request(list,settings)
 const answer={role:'assistant',text:''}
 list.push(answer)
 const s={id:String(++nextChatId),entry:c,answer,pending:'',frame:0,time:0,ended:false,
  started:performance.now(),progress:'等待回复',legacy:!phone.startChat}
 Object.assign(c,{run:s,runId:s.id,pending:true,notice:'',updated:Date.now(),scroll:null})
 if(!target)Object.assign(c,{draft:'',photo:'',photoChanged:!!photo,hasPhoto:false,effort:config.effort,model:config.model})
 if(!c.label)c.label=text.slice(0,120)||'照片'
 if(visible){stream=s;busy=true}
 chatRuns.set(s.id,s)
 clearTimeout(c.draftTimer)
 if(!target){photo='';input.value='';fitComposer(input)}
 if(!storeEntry(c,true))return finishChat(s,'本机空间不足，消息未发送')
 if(visible){messages();tools()}
 refreshWork()
 armWatchdog(s)
 try{
  const msg=s.legacy?phone.chat(JSON.stringify(payload)):phone.startChat(s.id,JSON.stringify(payload))
  if(!s.legacy&&msg)finishChat(s,String(msg))
 }catch{finishChat(s,'无法启动请求，请检查连接设置')}
}
function armWatchdog(s){
 clearTimeout(s.timeout)
 s.timeout=setTimeout(()=>{
  if(!chatRuns.has(s.id))return
  stopRequest(s);finishChat(s,'长时间没有收到回复，未自动重发')
 },180000)
}
function stopRequest(s){
 if(s.legacy)phone.stop?.()
 else phone.stopChat(s.id)
}
function checkpointChat(s){
 clearTimeout(s.checkpoint);s.checkpoint=null
 if(!phone?.checkpointChat||!chatRuns.has(s.id))return
 const text=s.answer.text+s.pending
 if(!text||text.length===s.savedLength)return
 try{
  if(phone.checkpointChat(s.entry.id,s.id,text))s.savedLength=text.length
 }catch{} // Final body save still reports storage errors.
}
function finishChat(s,error){
 if(!s||!chatRuns.delete(s.id))return
 // A logical SSE completion can precede the HTTP FIN by minutes. Retire the
 // native call so a slow proxy cannot hold a concurrency slot indefinitely.
 if(!s.legacy&&!s.released)phone.releaseChat?.(s.id)
 clearTimeout(s.timeout);clearTimeout(s.checkpoint);cancelAnimationFrame(s.frame)
 const c=s.entry,visible=stream===s,list=c.messages,last=s.answer
 if(visible)saveDraft(true)
 if(error!=='已停止')last.text+=s.pending
 if(last.events)last.events=last.events.filter(e=>e.at<=last.text.length&&!e.running)
 if(!last.text&&!error)error='没有收到文字回复，请检查接口和模型'
 c.run=null;c.pending=false;delete c.runId;c.updated=Date.now()
 c.unread=error!=='已停止'&&(!visible||document.hidden)
 c.notice=error||''
 if(error)pauseQueue(c)
 if(error&&!last.text){
  list.pop()
  recoverPrompt(c,list.pop())
 }
 if(visible){
  const follow=nearBottom(),top=main.scrollTop
  stream=null;busy=false;photo=c.photo||''
  if(error)silence()
  else if(audio==='voice')phone.speak(last.text)
  restoreComposer(c)
  messages()
  if(!follow)main.scrollTop=top
  updateJump()
  tools()
 }
 if(storeEntry(c,true)&&!error)dispatchQueued(c,false)
 trimLoadedChats();refreshWork()
}
function progress(s,label){
 s.progress=label
 if(stream!==s)return
 const el=$('.live')
 if(el&&el.textContent!==label)el.innerHTML=label?'<span>'+esc(label)+'</span>':''
}
function flushText(s){
 cancelAnimationFrame(s.frame);s.frame=0
 s.answer.text+=s.pending;s.pending=''
}
function paintChat(s,now){
 s.frame=0
 if(!chatRuns.has(s.id))return
 if(stream!==s||document.hidden){
  flushText(s)
  if(s.ended)finishChat(s)
  return
 }
 const elapsed=s.time?now-s.time:24
 if(elapsed<22){queuePaint(s);return}
 s.time=now
 // Drain a large backlog quickly, then return to the incoming stream's pace.
 let end=Math.min(s.pending.length,Math.max(1,Math.floor(Math.min(90,elapsed)*(.052+s.pending.length/(s.ended?225:480)))))
 if(end<s.pending.length&&/[\uD800-\uDBFF]/.test(s.pending[end-1]))end++
 s.answer.text+=s.pending.slice(0,end)
 s.pending=s.pending.slice(end)
 const target=$('#currentAnswer')
 if(target){
  const follow=nearBottom()
  target.classList.toggle('writing',!!s.answer.text)
  paintAnswer(target,s.answer)
  if(follow)main.scrollTop=main.scrollHeight
 }
 if(s.pending)queuePaint(s)
 else if(s.ended)finishChat(s)
}
function queuePaint(s){
 if(!s.frame)s.frame=requestAnimationFrame(now=>paintChat(s,now))
}
function appendChat(s,text){
 if(typeof text!=='string'||!text)return
 if(phone?.checkpointChat&&!s.checkpoint){
  s.checkpoint=setTimeout(()=>checkpointChat(s),s.savedLength?12000:3000)
 }
 if(s.progress)progress(s,'')
 if(stream!==s||document.hidden){flushText(s);s.answer.text+=text;return}
 s.pending+=text
 queuePaint(s)
}
function completeChat(s){
 s.ended=true;clearTimeout(s.timeout)
 if(!s.legacy){phone.releaseChat?.(s.id);s.released=true}
 if(!s.pending||stream!==s||document.hidden)finishChat(s)
}
function chatStep(s,id,kind,detail,running){
 const m=s.answer
 m.events??=[]
 let e=m.events.find(v=>v.id===id)
 if(!e){e={id,at:m.text.length+s.pending.length};m.events.push(e)}
 Object.assign(e,{kind,detail,running})
 if(stream===s&&!document.hidden){
  const follow=nearBottom(),el=$('#currentAnswer')
  if(el)paintAnswer(el,m)
  if(follow)main.scrollTop=main.scrollHeight
 }
}
function streamItem(s,item,done){
 if(!item)return
 const m=s.answer,id=item.id||item.type
 if(item.type==='reasoning'){
  const summary=item.summary?.map(x=>x.text).filter(Boolean).join('\n')
  if(summary)chatStep(s,id,'reasoning',summary,false)
  progress(s,done?'正在准备回复':'正在思考')
 }else if(item.type==='web_search_call'){
  const a=item.action||{},page=['open_page','find','find_in_page'].includes(a.type)
  const detail=a.url||a.query||a.queries?.join('、')||''
  chatStep(s,id,page?'openPage':'webSearch',detail,!done)
  progress(s,'')
 }else if(item.type==='code_interpreter_call'){
  chatStep(s,id,'code',item.code||'',!done)
  progress(s,'')
 }else if(item.type==='message'&&done){
  const citations=(item.content||[]).flatMap(c=>c.annotations||[]).filter(a=>a.type==='url_citation')
  if(citations.length){
   const full=m.text+s.pending,body=item.content.map(c=>c.text||'').join('')
   const offset=Math.max(0,full.lastIndexOf(body))
   m.citations??=[]
   for(const c of citations){
    const start_index=c.start_index+offset,end_index=c.end_index+offset
    if(!m.citations.some(a=>a.start_index===start_index))m.citations.push({start_index,end_index,url:c.url})
   }
  }
 }
}
function receiveChat(id,event,value){
 const s=chatRuns.get(id)
 if(!s||s.ended)return
 if(event==='batch'){
  for(const line of value.split('\n')){
   receiveChat(id,'data',line)
   if(s.ended||!chatRuns.has(id))break
  }
  return
 }
 if(event==='error')return finishChat(s,value||'连接中断')
 if(event==='end'&&s.expectsEnd&&!s.textDone)return finishChat(s,'回复中断，已保留收到的内容')
 if(event==='end'||value==='[DONE]')return completeChat(s)
 if(event!=='data'||!value)return
 armWatchdog(s)
 let m
 try{m=JSON.parse(value)}catch{return finishChat(s,'接口返回的数据无法解析')}
 const type=m?.type,reply=s.answer
 if(!m||m.error||type==='error'||type==='response.failed')return finishChat(s,'模型请求失败，请检查参数')
 if(type?.startsWith('response.'))s.expectsEnd=true
 if(type==='response.output_text.delta'||type==='response.refusal.delta'){
  s.textDone=false;appendChat(s,m.delta)
 }else if(type==='response.output_text.done'||type==='response.refusal.done'){
  s.textDone=true
  const full=reply.text+s.pending,done=m.text||m.refusal||''
  if(done.startsWith(full))appendChat(s,done.slice(full.length))
 }else if(m.choices){
  const choice=m.choices[0]
  appendChat(s,choice?.delta?.content||choice?.message?.content)
  if(choice?.finish_reason==='length')return finishChat(s,'已达到本次回复长度上限')
  if(!s.legacy){s.expectsEnd=true;if(choice?.finish_reason||choice?.message)s.textDone=true}
 }else if(type==='response.output_item.added'||type==='response.output_item.done')streamItem(s,m.item,type.endsWith('.done'))
 else if(type==='response.reasoning_summary_text.delta'||type==='response.reasoning_summary_text.done'){
  const id=m.item_id||'reasoning'
  const prior=reply.events?.find(e=>e.id===id)?.detail||''
  const next=type.endsWith('.delta')?prior+(m.delta||''):prior||m.text
  if(next)chatStep(s,id,'reasoning',next,false)
  progress(s,'正在思考')
 }else if(type==='response.web_search_call.in_progress'||type==='response.web_search_call.searching'){
  if(!reply.events?.some(e=>e.kind==='webSearch'&&e.running))progress(s,'正在搜索网页')
 }else if(type==='response.web_search_call.completed')progress(s,'正在整理资料')
 else if(type==='response.in_progress')progress(s,'正在处理请求')
 else if(type==='response.incomplete')return finishChat(s,'回复未完成，已保留收到的内容')
 else if(type==='response.completed'||m.output){
  const output=m.output||m.response?.output||[]
  const text=output.flatMap(v=>v.content||[]).map(c=>c.type==='output_text'?c.text:c.refusal||'').join('')
  const full=reply.text+s.pending
  if(text.startsWith(full))appendChat(s,text.slice(full.length))
  for(const item of output)streamItem(s,item,true)
  progress(s,'')
  completeChat(s)
 }
}
document.addEventListener('visibilitychange',()=>{
 if(!stream)return
 if(document.hidden){
  flushText(stream)
  if(stream.ended)finishChat(stream)
 }else{
  if(stream.entry.unread)stream.entry.unread=false
  queuePaint(stream)
 }
})
