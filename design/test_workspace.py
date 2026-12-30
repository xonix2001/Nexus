"""App-level regressions for concurrent local/remote work; no live credentials or API."""
import json
import os
from pathlib import Path
import sys
from playwright.sync_api import sync_playwright

BASE = Path(__file__).resolve().parent
MOCK = r"""
window.requests=[];window.sent=[];window.cancelled=[];window.stored=[]
window.chatsDb=JSON.parse(sessionStorage.chatLibrary||'{}')
window.clip=''
Object.defineProperty(navigator,'clipboard',{value:{writeText:async t=>clip=t}})
window.Phone={
 config:()=>JSON.stringify({model:'gpt-6.3-astra',catalog:[{id:'gpt-6.3-astra'}]}),
 hasApi:()=>true,save:()=>true,models:()=>{},silence:()=>{},connect:()=>{},quota:()=>{},
 uiSettings:()=>sessionStorage.stylePrefs||'{}',setUiSettings:s=>sessionStorage.stylePrefs=s,
 connInfo:()=>JSON.stringify({channel:'direct',wsOpen:true,bound:true,rttMs:29,apiRoute:'direct'}),
 photos:n=>window.pickCount=n,camera:()=>{},
 remote:s=>requests.push(JSON.parse(s)),
 startChat:(id,s)=>{sent.push({id,payload:JSON.parse(s)});return ''},stopChat:id=>cancelled.push(id),
 chatIndex:()=>JSON.stringify(Object.values(chatsDb).map(c=>c.meta)),
 readChat:(id,photo)=>chatsDb[id]?.[photo?'photo':'body']??'',
 saveChat:(meta,body,photo)=>{
  const m=JSON.parse(meta),row=chatsDb[m.id]??={}
  row.meta=m
  if(body!=='-')row.body=body
  if(photo!=='-')row.photo=photo
  stored.push([m.id,body.length,photo.length])
  sessionStorage.chatLibrary=JSON.stringify(chatsDb)
  return true
 },
 deleteChat:id=>{delete chatsDb[id];sessionStorage.chatLibrary=JSON.stringify(chatsDb);return true},
 searchChats:q=>JSON.stringify(Object.values(chatsDb).filter(x=>JSON.parse(x.body||'[]').some(m=>m.text?.toLowerCase().includes(q))).map(x=>x.meta.id))
}
window.fixturePhotos=(large=false)=>[0,1,2,3].map(k=>{
 const c=document.createElement('canvas'),w=c.width=large?1300:240,h=c.height=large?950:190,ctx=c.getContext('2d')
 if(large){
  const img=ctx.createImageData(w,h)
  let t=k+1
  for(let i=0;i<img.data.length;i+=4){
   t=(t*1664525+1013904223)>>>0
   img.data[i]=t>>24&255;img.data[i+1]=t>>16&255;img.data[i+2]=t>>8&255;img.data[i+3]=255
  }
  ctx.putImageData(img,0,0)
 }
 const colors=['#20677a','#455fbe','#8055ae','#178476']
 ctx.fillStyle=colors[k];ctx.fillRect(0,0,large?60:w,h)
 if(!large){
  ctx.strokeStyle='#ffffff9e';ctx.lineWidth=4;ctx.beginPath()
  for(let x=0;x<w;x++)ctx.lineTo(x,105+40*Math.sin(k+x/45)+9*Math.sin(k+x/13))
  ctx.stroke();ctx.font='bold 26px sans-serif';ctx.fillStyle='white';ctx.fillText('0'+(k+1),16,38)
 }
 return c.toDataURL('image/jpeg',.93)
})
"""
DEVICES = [dict(id='linux',session='y'),dict(id='default',session='w'),dict(id='mac',session='m')]
CAPS = dict(parallel=True,plan=True,skills=True,projects=True,multiImage=True)
PROJECTS = [dict(id='pr1',name='示例工具'),dict(id='pr2',name='可视化工作台')]
THREADS = [dict(id='old',title='整理测试记录',project='pr1',updatedAt=100)]

def test(page, width):
    page.set_default_timeout(4000)
    errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    page.add_init_script(MOCK)
    page.goto((BASE/os.getenv('NEXUS_PREVIEW','index.html')).as_uri())
    ev=page.evaluate
    def tap(name,root=''):
        assert not errors,errors
        page.locator(root+' [data-a="'+name+'"]:visible').first.tap()
        assert not errors,errors
    def text(s):
        page.fill('footer textarea',s)
    def shot(name):
        assert not errors,errors
        over=ev("""() => [...document.querySelectorAll('header,main,footer,aside,.workSheet,#tools,.photoRow,.drawer nav,.deviceLabel,.workRow,.appearance,.libraryRow,.sheetTitle,#readerFind')]
         .filter(e=>e.offsetWidth&&e.scrollWidth>e.clientWidth+1).map(e=>[e.className,e.id,e.clientWidth,e.scrollWidth])""")
        assert not over,(name,over)
        if width==390 and os.getenv('NEXUS_SHOTS'):
            page.screenshot(path=str(Path(os.environ['NEXUS_SHOTS'])/('workspace-'+name+'.png')))
    def local_event(i,kind,**data):
        ev("a=>receiveChat(sent[a.i].id,'data',JSON.stringify(a.payload))",
           dict(i=i,payload=dict(type='response.'+kind,**data)))
    def event(kind,index=0,**p):
        ev('p=>onRemote(p)',dict(**DEVICES[index],payload=dict(type=kind,**p)))
        assert not errors,errors
    def catalog(snapshots=()):
        ev("d=>onRemote({type:'devices',devices:d})",DEVICES)
        for s in snapshots:event('runSnapshot',**s)
        for i in range(3):
            for b in ['codex','antigravity']:
                event('list',index=i,projects=PROJECTS,threads=THREADS,device=['Linux','Windows','macOS'][i],
                  capabilities=CAPS,imageInput=True,version='v1',backend=b,backends=['codex','antigravity'])
    def last(op):
        return ev("op=>requests.findLast(r=>r.payload?.op===op)?.payload",op)
    def jump(title):
        if width<840 and ev('!remote'):
            tap('menu','header')
            tap('work','#drawerWork')
        else:
            tap('work')
        page.locator('.workRow').filter(has_text=title).first.tap()
    def image_batch(n=4):
        tap('attach');tap('gallery')
        assert ev('pickCount')==4
        ev("n=>receive('photoBatch',JSON.stringify(fixturePhotos().slice(0,n)))",n)
        assert page.locator('#tools img').count()==n
    ev("receive('conn',Phone.connInfo())")
    assert not page.is_visible('header [data-a=work]')
    shot('home')
    text('比较四组曲线的变化')
    image_batch()
    tap('removePhoto:1')
    assert ev('imageList(photo).length===3')
    tap('attach');tap('camera');ev("receive('photo',fixturePhotos()[1])")
    assert ev("imageList(photo).length===4")
    shot('photos')
    tap('zoomPhoto')
    assert page.inner_text('#photoPosition')=='1 / 4'
    assert page.locator('[data-a=prevPhoto]').is_disabled()
    tap('nextPhoto')
    assert ev("$('#photoViewport img').src===imageList(photo)[1]")
    page.keyboard.press('ArrowRight')
    assert page.inner_text('#photoPosition')=='3 / 4'
    tap('zoomIn')
    assert '150%' in page.inner_text('.zoomBar')
    def swipe():
        page.mouse.move(width*.8,380)
        page.mouse.down()
        page.mouse.move(width*.2,380,steps=8)
        page.mouse.up()
    swipe()
    assert page.inner_text('#photoPosition')=='3 / 4'
    tap('fit')
    swipe()
    assert ev("$('#photoViewport img').src===imageList(photo)[3]")
    assert page.locator('[data-a=nextPhoto]').is_disabled()
    shot('viewer')
    tap('cancel')
    assert ev("!photoZoom&&!$('#photoViewport')&&imageList(photo).length===4")
    tap('send')
    assert ev("sent[0].payload.input[0].content.length===5")
    local_event(0,'output_text.delta',delta='第一条的独立回复。')
    text('还要考虑数据量')
    tap('newTask')
    assert ev("$('header [data-a=work] .runCount').innerText==='1'")
    assert ev("""() => {
        const name=$('header .model span'), pill=$('header .model').getBoundingClientRect()
        return name.textContent==='6.3-Astra'&&name.scrollWidth<=name.clientWidth&&
         name.clientHeight<=Math.ceil(parseFloat(getComputedStyle(name).lineHeight))&&$('header [data-a=reason]')&&
         pill.right<=$('header [data-a=newTask]').getBoundingClientRect().left
    }""")
    text('整理本周的开发安排');tap('send')
    assert ev("chatRuns.size===2 && sent[1].payload.input.length===1")
    local_event(1,'output_text.delta',delta='今天先整理数据。')
    tap('menu','#wideNav' if width>=840 else 'header')
    tap('remote','aside')
    catalog()
    tap('host:linux')
    ev("onRemote({id:'linux',session:'y',payload:{type:'unchanged'}}); requests.length=0;sync()")
    assert ev("requests.filter(x=>x.payload?.op==='list').map(x=>[x.id,x.payload.backend||'codex'])")==[['linux','codex']]
    tap('create:0')
    text('复核分析方法')
    image_batch()
    tap('send')
    send=last('send');submission=send['submission']
    assert len(send['image'])==4 and sum(map(len,send['image']))<=720000
    event('thread',submission=submission,id='live')
    event('delta',submission=submission,threadId='live',id='m',text='已读取项目。')
    page.locator('main .photoGrid img').nth(1).tap()
    assert page.inner_text('#photoPosition')=='2 / 4'
    tap('prevPhoto')
    assert ev("$('#photoViewport img').src===selected.task[0].image[0]")
    page.keyboard.press('Escape')
    tap('work')
    assert ev("""!$('.workLinks')&&!$('.findInWork').offsetWidth&&$('#workList .workRow')&&[...document.querySelectorAll('.workRow')].every(b=>b.scrollWidth<=b.clientWidth+1)""")
    page.fill('#workSearch','读取项目')
    tap('findHere')
    assert page.locator('mark.current').inner_text()=='读取项目'
    assert ev("document.activeElement===$('#readerFind input')")
    tap('findClose')
    event('question',submission=submission,threadId='live',id=88,questions=[dict(id='q',question='需要哪组数据？')])
    local_event(0,'output_text.delta',delta='四组趋势已整理。')
    local_event(0,'completed')
    assert ev("chatRuns.size===1&&library[0].unread&&library[0].draft==='还要考虑数据量'")
    tap('navigateBack');tap('create:1');text('等分析完成后生成图表')
    tap('work')
    assert page.locator('.workRow').count()==4
    assert '复核分析方法' in page.locator('.workRow').first.inner_text()
    shot('switcher')
    page.locator('.workRow').filter(has_text='本周').tap()
    assert '第一条' not in page.inner_text('main')
    tap('stop')
    assert ev('cancelled.length===1&&cancelled[0]===sent[1].id')
    local_event(1,'output_text.delta',delta='迟到的增量')
    assert '迟到' not in page.inner_text('main')
    jump('比较四组')
    assert ev("!busy&&active===0&&!library[0].unread")
    assert '第一条的独立回复。四组趋势已整理。' in page.inner_text('main')
    assert page.input_value('footer textarea')=='还要考虑数据量'
    tap('menu','#wideNav' if width>=840 else 'header')
    tap('editChat:0')
    page.fill('#chatName','统计分析笔记')
    tap('renameChat:0')
    tap('editChat:0');tap('pinChat:0')
    assert page.locator('.libraryRow').first.inner_text().startswith('统计分析笔记')
    shot('drawer')
    tap('search');page.fill('#searchChats','独立回复')
    page.wait_for_function("document.querySelectorAll('.libraryRow').length===1")
    tap('chat0')
    assert page.locator('mark.current').inner_text()=='独立回复'
    assert page.locator('#readerFind output').inner_text()=='1 / 1'
    shot('find')
    tap('findClose')
    jump('复核分析')
    text('原有草稿')
    before=ev("requests.filter(m=>m.payload?.op==='send').length")
    ev("receive('offline','网络中断')")
    assert ev("!selected&&offlineView&&main.innerText.includes('已读取项目')")
    text('在断线时继续编辑')
    page.keyboard.press('Control+Enter')
    shot('offline')
    ev("window.dispatchEvent(new Event('online'))")
    catalog([dict(busy=True,submission=submission,threadId='live',project='pr1',
       last=dict(submission=submission,operation='send',text='复核分析方法',answer='断线后同步了状态。'))])
    assert ev("selected.threadId==='live'&&selected.busy&&!offlineView")
    assert ev("imageList(selected.task[0].image).length===4")
    assert page.input_value('footer textarea')=='在断线时继续编辑'
    assert ev("requests.filter(m=>m.payload?.op==='send').length")==before
    event('done',submission=submission,threadId='live')
    ev("receive('offline','断开');onRemote({type:'devices',devices:[{id:'linux',session:'changed'}]})")
    assert ev("!selected&&!offlineView&&detachedDrafts.some(v=>v.text==='在断线时继续编辑')")
    assert ev("!requests.some(r=>r.payload?.op==='refreshGptQuota')")
    tap('menu','#wideNav' if width>=840 else 'header');tap('appearance','aside')
    tap('theme:dark');tap('size:larger');shot('dark')
    tap('rt.close');ev('navigate(false,0)')
    assert ev("app.classList.contains('dark')&&app.dataset.size==='larger'")
    tap('newTask')
    text('执行示例')
    tap('send')
    answer="## 分析结果\n\n\u0060\u0060\u0060python\nprint('数据准备完毕')\n\u0060\u0060\u0060\n\n"+("图表说明。"*120)
    local_event(2,'output_text.delta',delta=answer)
    page.wait_for_function('main.scrollHeight>main.clientHeight+160')
    ev('main.scrollTop=0')
    local_event(2,'completed')
    page.wait_for_function('!busy')
    assert ev("main.scrollTop<5 && !$('#latest').hidden"),ev("[main.scrollTop,main.scrollHeight,main.clientHeight,$('#latest').hidden]")
    tap('copyCode')
    assert ev('clip')=="print('数据准备完毕')\n"
    shot('reading')
    page.keyboard.press('Control+f')
    page.fill('#readerFind input','图表说明。')
    page.wait_for_function('findMatches.length===120')
    tap('findPrev')
    assert ev('findIndex===119')
    tap('findNext')
    assert ev('findIndex===0')
    page.fill('#readerFind input',"print('数据准备完毕')")
    page.wait_for_function('findMatches.length===1')
    assert page.locator('code mark.current').inner_text()=="print('数据准备完毕')"
    tap('copyCode')
    assert ev('clip')=="print('数据准备完毕')\n"
    shot('find-code')
    page.fill('#readerFind input','[.*(a)?]<b>')
    page.wait_for_function('findMatches.length===0')
    assert not page.locator('main b').count()
    page.keyboard.press('Escape')
    assert not page.locator('main mark,#readerFind').count()
    ev("main.scrollTop=0;updateJump()")
    tap('latest')
    assert ev('nearBottom()')
    text('保留这个草稿')
    image_batch(2)
    ev("saveDraft(true)")
    assert ev("stored.at(-1)[1]===1")
    page.reload()
    assert ev("app.dataset.size==='larger' && chats.every(x=>x===null) && sent.length===0"),ev("[app.dataset.size,preferences,chats.map(c=>c?.length),sent.length]")
    ev('navigate(false,2)')
    assert page.input_value('footer textarea')=='保留这个草稿' and page.locator('#tools img').count()==2
    assert page.locator('.compose [data-a=send]').count()==1
    tap('send')
    page.reload()
    ev('navigate(false,2)')
    assert ev('sent.length===0&&!busy&&library[2].notice&&imageList(photo).length===2')
    assert page.input_value('footer textarea')=='保留这个草稿'
    tap('menu','#wideNav' if width>=840 else 'header')
    tap('editChat:2');tap('askDelete:2');tap('editChat:2')
    assert ev('library.length===3')
    tap('askDelete:2');tap('deleteChat:2')
    assert ev("library.length===2&&active===-1")
    ev('back();navigate(true)')
    catalog()
    tap('host:linux');tap('create:1')
    assert ev("""() => {
     const middle=s=>{const b=$(s).getBoundingClientRect();return b.x+b.width/2}
     return ['.hostName','.projectSubtitle'].every(s=>Math.abs(middle(s)-middle('header'))<1)
    }""")
    assert ev("[...document.querySelectorAll('header button')].map(b=>b.dataset.a)")==['navigateBack','work']
    assert page.locator('[data-a="work"]:visible').count()==1
    if width==390:
        tap('attach');tap('gallery')
        ev('()=>acceptPhoto(fixturePhotos(true))')
        assert ev('imageList(selected.photo).length===4&&selected.photo.reduce((n,p)=>n+p.length,0)<=720000')
        text('带图草稿')
        tap('send')
        run=last('send')['submission']
        event('done',submission=run,reason='invalidTask',error='发送失败')
        assert page.input_value('footer textarea')=='带图草稿' and page.locator('#tools img').count()==4
    assert not errors,errors
    print(width,"PASS isolated concurrent chats, switcher, offscreen completion, scoped stop, media, drafts, session changes, history, dark, copy and scroll")

if __name__=='__main__':
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel=os.getenv('NEXUS_BROWSER'))
        for w in (390,320,430,900):
            with browser.new_page(viewport=dict(width=w,height=815),has_touch=True,reduced_motion='reduce') as p:
                test(p,w)
        browser.close()
