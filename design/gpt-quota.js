// Share the paired host's snapshot without opening a remote control session from chat.
let quota=null,quotaState='正在同步',quotaRequested=0,quotaTimer,quotaFallback,quotaHTTP=false
let gptPending=null,gptNotice='',quotaStale=false,gptCooldown=0
let gptRequest=Date.now()*1000
// A cold start can paint the last two percentages before the authenticated
// channel arrives. This preview never supplies account data or live controls.
let quotaPreview=null
function restoreQuotaPreview(){
 try{
  const cached=JSON.parse(phone?.quotaPreview?.()||'null')
  if(!cached||!Number.isFinite(cached.at)||![cached.five,cached.week].every(n=>Number.isFinite(n)&&n>=0&&n<=100))return
  const age=Date.now()-cached.at
  if(age<0||age>=180000)return
  quotaPreview=cached
  setTimeout(()=>{if(quotaPreview===cached){quotaPreview=null;renderGptQuota()}},180000-age)
 }catch{}
}
function saveQuotaPreview(data){
 quotaPreview=null
 if(!phone?.setQuotaPreview)return
 const at=Date.parse(data.fetched),five=data.five.left,week=data.week.left
 try{
  if(Number.isFinite(at)&&[five,week].every(n=>Number.isFinite(n)&&n>=0&&n<=100)){
   phone.setQuotaPreview(at,five,week)
  }else phone.setQuotaPreview(0,0,0)
 }catch{}
}
const qPct=n=>Number.isFinite(n)?Number(n.toFixed(1))+'%':'—'
const qTone=n=>!Number.isFinite(n)?'sub':n<15?'low':n<40?'watch':'safe'
const qStyle=n=>'style="--tone:var(--'+qTone(n)+');--arc:'+Math.max(0,Math.min(100,Number(n)||0))+'%"'
function qTime(iso){
 const d=new Date(iso)
 if(!iso||!Number.isFinite(+d))return '—'
 const pad=n=>String(n).padStart(2,'0')
 return (d.toDateString()===new Date().toDateString()?'':(d.getMonth()+1)+'/'+d.getDate()+' ')+pad(d.getHours())+':'+pad(d.getMinutes())
}
function quotaMini(){
 const line=(title,n)=>'<div '+qStyle(n)+'><div class="qLine">'+title+'<b>'+qPct(n)+'</b></div><i class="qBar"><i style="width:var(--arc)"></i></i></div>'
 const preview=!quota&&quotaPreview
 return '<button class="quota qMini" data-a="quota"><div class="qHead">GPT 剩余额度<small>'+
 (quota?(quotaStale?'上次同步':quota.available+'/'+quota.total+' 可用'):preview?'上次 '+qTime(preview.at):quotaState)+icon('chevron-right')+'</small></div>'+
 (quota||preview?'<div class="qPair">'+line('5 小时',quota?quota.five.left:preview.five)+line('7 天',quota?quota.week.left:preview.week)+'</div>':'')+'</button>'
}
function quotaDetails(expanded=false){
 const head='<div class="qHead"><h2 class="qTitle">GPT 剩余额度</h2>'+btn('close','','rt.close','circle','关闭')+'</div>'
 if(!quota){
  const preview=quotaPreview?'<div class="qPreview">上次快照 · '+qTime(quotaPreview.at)+
   '<div class="qPair">'+['five','week'].map((k,i)=>'<div '+qStyle(quotaPreview[k])+'>'+(i?'7 天':'5 小时')+
    '<b>'+qPct(quotaPreview[k])+'</b></div>').join('')+'</div></div>':''
  return head+preview+'<p>'+quotaState+'</p>'+(['未绑定手机','请重新绑定'].includes(quotaState)?btn('','绑定远程设备','pairSetup','solid'):quotaState==='正在同步'?'':btn('refresh','重新同步快照','retryQuota','qRetry'))
 }
 function dial(name,w){
  const n=w.left,ms=Date.parse(w.at)-Date.now(),minutes=Math.ceil(ms/60000)
  const countdown=minutes>=1440?Math.floor(minutes/1440)+' 天 '+Math.floor(minutes%1440/60)+' 小时':minutes>=60?Math.floor(minutes/60)+' 小时 '+minutes%60+' 分':minutes+' 分钟'
  const next=!w.at?(n==null?'暂无采样':'暂无重置计划'):ms<=0?'等待新快照':countdown+'后'+(w.release?'解限':'重置')
  return '<div class="qDial" '+qStyle(n)+'>'+name+'<div class="qRing"><b>'+qPct(n)+'</b></div><strong>'+next+'</strong></div>'
 }
 const states={weekly_exhausted:'周额用尽',five_hour_exhausted:'短时用尽',expired:'已过期',disabled:'停用',rate_limited:'限流',temp_paused:'暂停',overloaded:'冷却'}
 const row=(a,i)=>'<div>账号 '+String(i+1).padStart(2,'0')+'</div><div>'+qPct(a.five)+'</div><div>'+qPct(a.week)+'</div><b '+qStyle(a.state?0:100)+'>'+(a.state?states[a.state]||'不可用':a.five==null?'待采样':'可用')+'</b>'
 const stamp=qTime(quota.updated),oldest=qTime(quota.oldest)
 const source=quota.source==='live'?'手动查询结果':quota.source==='mixed'?'含手动查询结果':'Sub2API 快照'
 const reset=(label,w)=>w.at?'<div>'+label+' · '+qTime(w.at)+(w.release?' 解限':' 重置')+(w.gain?' · +'+qPct(w.gain):'')+'</div>':''
 return head+'<div class="qSummary"><span>'+quota.available+' / '+quota.total+' 个账号可用</span>'+
  btn('refresh',(quotaStale?'上次同步 ':'同步 ')+qTime(quota.fetched),'syncQuota','qSync','只同步 Sub2API 快照，不查询账号')+'</div>'+
  '<div class="qPair">'+dial('5 小时',quota.five)+dial('7 天',quota.week)+'</div>'+
  '<div class="qSource"><strong>账号明细</strong><button data-a="refreshGpt" disabled>'+icon('refresh')+'<span>刷新真实额度</span></button></div>'+
  '<small class="qInfo" role="status" id="qStatus"></small>'+
  '<div class="qTable"><small>账号</small><small>5 小时</small><small>7 天</small><small>状态</small>'+quota.accounts.map(row).join('')+'</div>'+
  '<details class="qNotes"'+(expanded?' open':'')+'><summary>数据说明'+icon('chevron-down')+'</summary>'+
  '<div>'+source+' · 采样 '+(stamp===oldest?stamp:oldest+' – '+stamp)+'</div>'+
  reset('5 小时',quota.five)+reset('7 天',quota.week)+
  '<p>每分钟只同步 Sub2API 已有数据，不主动查询账号。按已采样账号等权计算'+(quota.mixed?'，含不同套餐':'')+'。周额度用尽时，5 小时可用额度计为 0。</p></details>'
}

// Reads and live probes use different operations. Neither timers, reconnects,
// nor a failed read can reach the account-query operation below.
function syncGptSnapshot(force=false){
 if(document.hidden||!phone||['未绑定手机','请重新绑定'].includes(quotaState))return
 const now=Date.now()
 if(!force&&(quotaTimer||gptPending||now-quotaRequested<8000))return
 clearQuotaRead()
 quotaRequested=now
 if(!quota){quotaState='正在同步';renderGptQuota()}
 const readHTTP=()=>{
  if(!phone.quota)return setQuota(null,'请更新 Nexus')
  quotaHTTP=true
  phone.quota()
 }
 quotaTimer=setTimeout(()=>setQuota(null),7500)
 updateGptButton()
 if(connected&&connInfo?.wsOpen!==false&&phone.remote){
  quotaFallback=setTimeout(readHTTP,quota?1500:900)
  phone.remote(JSON.stringify({type:'quota'}))
 }else readHTTP()
}
function clearQuotaRead(){
 clearTimeout(quotaTimer);clearTimeout(quotaFallback);quotaTimer=null;quotaHTTP=false
}
function renderGptQuota(){
 document.querySelectorAll('.qSlot').forEach(el=>el.innerHTML=quotaMini())
 if($('#quotaDetails')){
  $('#quotaDetails').innerHTML=quotaDetails($(".qNotes")?.open)
  updateGptButton()
 }
}
function resetGptQuota(message='正在同步'){
 clearQuotaRead();clearTimeout(gptPending?.timer)
 if(quota||quotaPreview)try{phone?.setQuotaPreview?.(0,0,0)}catch{}
 quotaPreview=null
 quota=null;quotaState=message;quotaRequested=0;quotaStale=false
 gptPending=null;gptNotice='';gptCooldown=0
 renderGptQuota()
}
function setQuota(data,state='暂时不可用'){
 clearQuotaRead()
 const valid=data?.version===1&&data.five&&data.week&&Array.isArray(data.accounts)&&Number.isInteger(data.available)&&Number.isInteger(data.total)
 if(valid&&Date.parse(data.fetched)<Date.parse(quota?.fetched))return updateGptButton()
 if(valid){
  if(!quota||data.fetched!==quota.fetched)saveQuotaPreview(data)
  quota=data
  if(data.manualUntil)gptCooldown=Math.max(gptCooldown,data.manualUntil*1000)
 }
 quotaStale=!valid&&!!quota
 quotaState=state
 renderGptQuota()
}
function openQuota(){
 sheet('<div class="quota" id="quotaDetails">'+quotaDetails()+'</div>')
 updateGptButton()
 syncGptSnapshot()
}
function quotaHost(){
 const d=[...hosts.values()].find(h=>h.session&&h.gptQuotaRefresh)
 return connected&&connInfo?.wsOpen!==false&&d?.session&&d.gptQuotaRefresh?d:null
}
function remainingGptWait(){
 return Math.ceil((Math.max(gptCooldown,(quota?.manualUntil||0)*1000)-Date.now())/1000)
}
function updateGptButton(){
 const sync=$('#quotaDetails .qSync')
 if(sync){
  sync.disabled=!!(quotaTimer||gptPending)
  sync.setAttribute('aria-busy',String(!!quotaTimer))
 }
 const b=$('#quotaDetails [data-a=refreshGpt]')
 if(!b)return
 const wait=remainingGptWait(),ready=quotaHost(),none=quota?.refreshable===0
 b.disabled=!!gptPending||!ready||wait>0||none
 b.setAttribute('aria-busy',String(!!gptPending))
 b.querySelector('span').textContent=gptPending?'查询中…':wait>0?'约 '+Math.min(5,Math.ceil(wait/60))+' 分钟后可查':'刷新真实额度'
 $('#qStatus').textContent=gptPending?'正在向账号查询，离开面板也会继续。':
  quotaStale?'已保留上次同步结果。点上方时间可重试同步快照。':
  gptNotice||(!ready?'当前仅显示快照，连接支持额度查询的主机 后可主动查询。':
  none?'当前没有可查询的账号。':'')
}
function askGptRefresh(){
 const d=quotaHost()
 if(!d||gptPending||remainingGptWait()>0||!quota||quota.refreshable===0)return openQuota()
 sheet('<section id="qConfirm" role="dialog" aria-label="刷新真实额度" data-session="'+esc(d.session)+'">'+
  '<h2>刷新真实额度？</h2><p>这次将通过 Sub2API 查询 '+(quota.refreshable??quota.total)+' 个账号的最新额度。所有设备共用 5 分钟的查询间隔。</p>'+
  '<div class="row">'+btn('','取消','cancelGptRefresh')+btn('','确认刷新','confirmGptRefresh','solid')+'</div></section>')
}
function confirmGptRefresh(){
 const d=quotaHost(),ask=$('#qConfirm')
 if(!ask||document.hidden||!d||d.session!==ask.dataset.session||gptPending||remainingGptWait()>0||!quota||quota.refreshable===0)return openQuota()
 const request=++gptRequest
 gptPending={request,host:d.id,session:d.session,timer:setTimeout(()=>endGptRefresh('未收到结果，未自动重试'),50000)}
 gptNotice=''
 openQuota()
 route(d.panes.codex,{op:'refreshGptQuota',request,confirmed:true})
}
function endGptRefresh(notice){
 if(!gptPending)return
 clearTimeout(gptPending.timer);gptPending=null;gptNotice=notice
 updateGptButton()
 setTimeout(()=>{if(gptNotice===notice){gptNotice='';updateGptButton()}},12000)
}
function gptRefreshResult(d,p){
 if(!gptPending||d.id!==gptPending.host||gptPending.session!==d.session||p.request!==gptPending.request)return
 if(p.quota)setQuota(p.quota)
 if(p.result==='cooldown'&&p.wait>0)gptCooldown=Date.now()+p.wait*1000
 const label={ok:'已更新 '+Number(p.updated)+' 个账号的真实额度。',partial:'已更新 '+Number(p.updated)+' 个账号，另有 '+Number(p.failed)+' 个查询失败。',
  busy:'主机正在同步，请稍后再试。',empty:'没有可查询的账号。',cooldown:'近期已有设备查询，未重复请求。',unavailable:'请检查主机上的 Nexus 代理。'}
 endGptRefresh(label[p.result]||'查询失败，已保留快照。不会自动重试。')
 if(!p.quota)syncGptSnapshot(true)
}
