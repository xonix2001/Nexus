const nearBottom=()=>main.scrollHeight-main.clientHeight-main.scrollTop<90
let photoZoom
const pendingFrames=new WeakMap()
let findMatches=[],findIndex=-1,findTimer
function clearHighlights(){
 const parents=new Set()
 for(const mark of findMatches){
  if(!mark.isConnected)continue
  parents.add(mark.parentNode)
  mark.replaceWith(...mark.childNodes)
 }
 for(const p of parents)p.normalize()
 findMatches=[];findIndex=-1
}
function closeFind(){
 const bar=$('#readerFind')
 if(!bar)return
 clearTimeout(findTimer)
 clearHighlights();bar.remove()
}
function pointToMatch(n,scroll=true){
 if(!$('#readerFind'))return
 const count=findMatches.length
 if(count){
  findMatches[findIndex]?.classList.remove('current')
  findIndex=(n+count)%count
  const mark=findMatches[findIndex]
  mark.classList.add('current')
  if(scroll)mark.scrollIntoView({block:'center',inline:'nearest'})
 }
 $('#readerFind output').textContent=(count?findIndex+1:0)+' / '+count+(count>=500?'+':'')
 for(const b of document.querySelectorAll('#readerFind [data-step]'))b.disabled=count<2
 updateJump()
}
function scanConversation(scroll=true){
 const input=$('#readerFind input')
 if(!input)return
 clearTimeout(findTimer)
 const previous=findIndex
 clearHighlights()
 const query=input.value.trim()
 if(query){
  const literal=new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'giu')
  const walker=document.createTreeWalker(main,NodeFilter.SHOW_TEXT)
  const nodes=[]
  while(walker.nextNode()){
   const t=walker.currentNode,el=t.parentElement
   if(el.closest('.bubble,.answer')&&!el.closest('.activity,.codeBlock>div,button,.turnProcess:not([open])'))nodes.push(t)
  }
  // Work with text nodes only. Search must never reparse a user query as
  // markup, expand closed tools or replace an attachment.
  for(const node of nodes){
   const text=node.nodeValue
   let pos=0,fragment
   for(const m of text.matchAll(literal)){
    fragment??=document.createDocumentFragment()
    const mark=document.createElement('mark')
    mark.textContent=m[0];mark.className='hit'
    fragment.append(text.slice(pos,m.index),mark)
    findMatches.push(mark);pos=m.index+m[0].length
    if(findMatches.length>=500)break
   }
   if(fragment){fragment.append(text.slice(pos));node.replaceWith(fragment)}
   if(findMatches.length>=500)break
  }
 }
 pointToMatch(scroll||previous<0?0:Math.min(previous,findMatches.length-1),scroll)
}
function findInChat(query='',focus=false){
 if(offlineView||remote&&selected?.view!=='chat'||!main.querySelector('.answer,.bubble'))return
 closeFind()
 $('header').insertAdjacentHTML('afterend','<div id="readerFind" role="search">'+icon('search')+
  '<input type="search" aria-label="在对话内查找" placeholder="在对话内查找" autocomplete="off"><output aria-live="polite"></output>'+
  '<button data-step="-1" data-a="findPrev" aria-label="上一处">'+icon('down')+'</button>'+
  '<button data-step="1" data-a="findNext" aria-label="下一处">'+icon('down')+'</button>'+
  btn('close','','findClose','circle','结束查找')+'</div>')
 const input=$('#readerFind input')
 input.value=query
 input.oninput=()=>{clearTimeout(findTimer);findTimer=setTimeout(scanConversation,100)}
 input.onkeydown=e=>{
  if(e.isComposing||e.key!=='Enter')return
  e.preventDefault();moveMatch(e.shiftKey?-1:1)
 }
 if(focus){input.focus();input.select()}
 scanConversation()
 if(!focus&&!findMatches.length)closeFind()
}
function moveMatch(step){
 if(findMatches.some(m=>!m.isConnected))scanConversation(false)
 pointToMatch(findIndex+step)
}
function updateJump(){
 const jump=$('#latest')
 const approval=selected?.approvals.length&&main.querySelector('.approvalBox')
 const waiting=!!approval&&approval.getBoundingClientRect().bottom>main.getBoundingClientRect().bottom+4
 const name=waiting?'查看审批':'回到最新消息'
 if(jump.getAttribute('aria-label')!==name){
  jump.classList.toggle('toApproval',waiting)
  jump.setAttribute('aria-label',name)
  jump.innerHTML=icon('down')+(waiting?name:'')
 }
 jump.hidden=!!(remote&&selected?.view!=='chat'&&!offlineView||!waiting&&nearBottom()||main.clientHeight<120||!shade.hidden)
}
function initReader(){
 $('#latest').innerHTML=icon('down')
 main.addEventListener('scroll',updateJump,{passive:true})
 main.addEventListener('toggle',e=>{
  if(!e.target.matches('.turnProcess')||!main.contains(e.target))return
  showProcessDetails(e.target)
  if(!e.target.open&&e.target.getBoundingClientRect().top<main.getBoundingClientRect().top)
   e.target.scrollIntoView({block:'start'})
  if($('#readerFind'))scanConversation(false)
  updateJump()
 },true)
 let footerWidth=0
 new ResizeObserver(([entry])=>{
  const width=entry.contentRect.width
  if(width&&width!==footerWidth){
   footerWidth=width
   fitComposer($('.compose textarea'))
  }
  $('#latest').style.bottom=($('footer').offsetHeight+12)+'px'
  updateJump()
 }).observe($('footer'))
 new MutationObserver(()=>{
  const modal=!shade.hidden
  if(photoZoom&&(!modal||!aside.classList.contains('imagePreview'))){
   photoZoom=null
   if(aside.classList.contains('imagePreview'))aside.replaceChildren()
  }
  for(const el of document.querySelectorAll('#app>header,main,footer,#wideNav,#readerFind'))el.inert=modal
  updateJump()
 }).observe(shade,{attributes:true,attributeFilter:['hidden']})
 aside.setAttribute('role','dialog')
 aside.setAttribute('aria-modal','true')
 const originalFence=md.renderer.rules.fence
 md.renderer.rules.fence=(tokens,i,options,env,self)=>{
  const label=tokens[i].info.trim().split(/\s+/)[0].slice(0,32)||'代码'
  return '<div class="codeBlock"><div><span>'+esc(label)+'</span>'+
   btn('copy','复制','copyCode','','复制代码')+'</div>'+originalFence(tokens,i,options,env,self)+'</div>'
 }
 // All local conversations share a single tick, independent of the number of
 // outstanding streams. No background rendering or quota request is involved.
 setInterval(()=>{
  const el=$('.live')
  const start=remote?selected?.started:stream?.started
  if(!document.hidden&&remote&&selected?.busy&&el?.firstElementChild){
   const label=remoteProgress(selected)
   if(el.firstElementChild.textContent!==label)el.firstElementChild.textContent=label
  }
  if(!document.hidden&&el?.hasChildNodes()&&start!=null)el.dataset.elapsed=Math.floor((performance.now()-start)/1000)+' 秒'
 },1000)
}
function paintAnswer(el,m){
 const offsets=Array.from(el.querySelectorAll('pre,.tableScroll'),e=>e.scrollLeft)
 replaceKeepingSteps(el,answerText(m))
 if(offsets.some(Boolean))el.querySelectorAll('pre,.tableScroll').forEach((e,i)=>e.scrollLeft=offsets[i]||0)
}
function scheduleDelta(h,m){
 if(document.hidden||pendingFrames.has(m))return
 function update(){
  if(h!==selected||!h.busy||h.task.at(-1)!==m)return
  const answers=main.querySelectorAll('.answer')
  if(!answers.length)return
  const follow=nearBottom()
  paintAnswer(answers[answers.length-1],m)
  if(follow)main.scrollTop=main.scrollHeight
  updateJump()
 }
 // Instant first delta, then one render per frame even if the bridge
 // delivers a large group of tokens in a single event-loop turn.
 update()
 const length=m.text.length
 pendingFrames.set(m,requestAnimationFrame(()=>{
  pendingFrames.delete(m)
  if(length!==m.text.length)update()
 }))
}
document.addEventListener('visibilitychange',()=>{
 if(!document.hidden&&typeof selected!=='undefined'&&selected?.busy&&selected.view==='chat')messages(true)
})
async function copyText(b,a){
 let text=''
 if(a==='copyCode')text=b.closest('.codeBlock').querySelector('code').textContent
 else{
  const clone=b.previousElementSibling.cloneNode(true)
  clone.querySelectorAll('.activity,.codeBlock>div').forEach(el=>el.remove())
  clone.querySelectorAll('br').forEach(el=>el.replaceWith('\n'))
  clone.querySelectorAll('td,th').forEach(td=>td.append('\t'))
  clone.querySelectorAll('p,pre,li,tr,h1,h2,h3,h4,h5,h6').forEach(el=>el.append('\n'))
  text=clone.textContent.replace(/[ \t]+\n/g,'\n').replace(/\n{3,}/g,'\n\n').trim()
 }
 try{
  await navigator.clipboard.writeText(text)
 }catch{
  if(!phone?.copyText?.(text))return toast('请长按选择文字复制')
 }
 const before=b.innerHTML
 if(b.dataset.copied)return
 b.dataset.copied='1'
 b.innerHTML=icon('check')+(a==='copyCode'?'已复制':'')
 setTimeout(()=>{delete b.dataset.copied;b.innerHTML=before},1500)
}
function photoChips(value,removable=true){
 const items=imageList(value)
 const chips=items.map((image,i)=>'<div class="photoChip">'+
  btn('','<img alt="已选照片" src="'+esc(image)+'">','zoomPhoto','','预览第 '+(i+1)+' 张照片')+
  (removable?btn('close','',i?'removePhoto:'+i:'removePhoto','circle','移除第 '+(i+1)+' 张照片'):'')+'</div>').join('')
 return items.length>1?'<div class="photoRow">'+chips+'</div>':chips
}
function messagePhotos(value){
 const items=imageList(value)
 if(!items.length)return ''
 const html=items.map((img,i)=>'<img loading="lazy" alt="照片 '+(i+1)+'" src="'+esc(img)+'">').join('')
 return items.length>1?'<div class="photoGrid">'+html+'</div>':html
}
function showImage(img){
 if(!img?.src?.startsWith('data:image/'))return
 const group=img.closest('.inlinePreview')?img.closest('.answer'):img.closest('.photoGrid,.photoRow,.stepPhotos')
 const images=group?[...group.querySelectorAll(group.classList.contains('answer')?'.inlinePreview img':'img')].filter(i=>i.src.startsWith('data:image/')):[img]
 let index=images.indexOf(img)
 const many=images.length>1
 sheet('<div id="photoViewport"><img draggable="false" alt="图片预览"></div>'+
  (many?'<output id="photoPosition" aria-live="polite"></output>':'')+
  '<div class="zoomBar">'+(many?btn('chevron-right','','prevPhoto','circle','上一张'):'')+
  btn('minus','','zoomOut','circle','缩小')+btn('','100%','fit','','适应屏幕')+
  btn('plus','','zoomIn','circle','放大')+(many?btn('chevron-right','','nextPhoto','circle','下一张'):'')+'</div>'+
  btn('close','','cancel','circle closePreview','关闭预览'),'imagePreview')
 const el=$('#photoViewport'),target=el.querySelector('img')
 let scale=1,x=0,y=0,start,previous=0,multiTouch=false
 const pointers=new Map()
 const mid=()=>{
  const [p,q=p]=[...pointers.values()]
  return {x:(p.x+q.x)/2,y:(p.y+q.y)/2,d:Math.hypot(p.x-q.x,p.y-q.y)||1}
 }
 const limit=(n,max)=>Math.min(Math.max(n,-max),max)
 function drawPhoto(value,left,top){
  scale=Math.min(6,Math.max(1,value))
  x=limit(left,Math.max(0,(target.width*scale-el.clientWidth)/2))
  y=limit(top,Math.max(0,(target.height*scale-el.clientHeight)/2))
  target.style.transform='translate('+x+'px,'+y+'px) scale('+scale+')'
  $('[data-a=fit]').textContent=Math.round(scale*100)+'%'
 }
 function showAt(i){
  if(i<0||i>=images.length)return
  index=i;previous=0
  if(many){
   $('#photoPosition').textContent=(i+1)+' / '+images.length
   $('[data-a=prevPhoto]').disabled=i===0
   $('[data-a=nextPhoto]').disabled=i===images.length-1
  }
  target.alt='照片 '+(i+1)
  target.src=images[i].src
  drawPhoto(1,0,0)
 }
 photoZoom=a=>{
  if(pointers.size)return
  if(a==='prevPhoto'||a==='nextPhoto')return showAt(index+(a==='prevPhoto'?-1:1))
  drawPhoto(a==='fit'?1:scale*(a==='zoomIn'?1.5:1/1.5),x,y)
 }
 showAt(index)
 el.onpointerdown=e=>{
  if(e.pointerType==='mouse'&&e.button!==0)return
  e.preventDefault()
  el.setPointerCapture(e.pointerId)
  pointers.set(e.pointerId,e)
  multiTouch=pointers.size>1
  start={...mid(),scale,left:x,top:y}
 }
 el.onpointermove=e=>{
  if(!pointers.has(e.pointerId))return
  pointers.set(e.pointerId,e)
  const p=mid(),rect=el.getBoundingClientRect()
  const ratio=Math.max(1,Math.min(6,start.scale*p.d/start.d))/start.scale
  const left=start.left+p.x-start.x+(1-ratio)*(start.x-rect.x-rect.width/2-start.left)
  const top=start.top+p.y-start.y+(1-ratio)*(start.y-rect.y-rect.height/2-start.top)
  drawPhoto(start.scale*ratio,left,top)
 }
 el.onpointercancel=el.onpointerup=e=>{
  if(!pointers.delete(e.pointerId))return
  if(pointers.size){start={...mid(),scale,left:x,top:y};previous=0;return}
  if(e.type!=='pointerup'||multiTouch){previous=0;return}
  const dx=e.x-start.x,dy=e.y-start.y
  if(many&&start.scale===1&&Math.abs(dx)>48&&Math.abs(dx)>1.5*Math.abs(dy)){
   showAt(index+(dx<0?1:-1))
  }else if(Math.hypot(dx,dy)<8){
   if(previous&&e.timeStamp-previous<320){drawPhoto(scale>1?1:2.5,0,0);previous=0}
   else previous=e.timeStamp
  }
 }
}
function zoomPhoto(a){photoZoom?.(a)}
