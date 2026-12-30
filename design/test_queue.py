"""Mobile composer, local continuation and remote turn controls. No live endpoints."""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright
from test_workspace import MOCK, BASE, DEVICES, CAPS, PROJECTS


def check(page, width):
    page.set_default_timeout(3000)
    errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    page.add_init_script(MOCK)
    page.goto((BASE/os.getenv('NEXUS_PREVIEW','index.html')).as_uri())
    ev=page.evaluate
    def click(key):
        page.locator(f'[data-a="{key}"]:visible').first.tap()
        assert not errors,errors
    def control(key):
        page.locator(f'[data-a^="queue.{key}:"]:visible').first.tap()
        assert not errors,errors
    def put(s,action='enqueue'):
        page.fill('footer textarea',s)
        click(action)
    def shot(name):
        assert ev("['header','footer','.queuedList'].every(s=>!$(s)||$(s).scrollWidth<=$(s).clientWidth+1)")
        if width==384 and os.getenv('NEXUS_SHOTS'):
            page.screenshot(path=Path(os.environ['NEXUS_SHOTS'])/(name+'.png'))
    def finish(i):
        ev("""i=>{
         receiveChat(sent[i].id,'data',JSON.stringify({type:'response.output_text.delta',delta:'完成'}))
         receiveChat(sent[i].id,'data',JSON.stringify({type:'response.completed'}))
        }""",i)
    def event(kind,**fields):
        ev('p=>onRemote({id:"linux",session:"y",payload:p})',dict(type=kind,**fields))
        assert not errors,errors
    def last(op):
        return ev("op=>requests.findLast(r=>r.payload?.op===op).payload",op)
    def catalog():
        ev("d=>onRemote({type:'devices',devices:d})",DEVICES[:1])
        event('list',device='Linux',projects=PROJECTS,threads=[],capabilities=dict(**CAPS,steer=True),version='v1')
    click('menu')
    assert ev("""['#drawerStart [data-a=new]','#drawerWork button'].every(s=>getComputedStyle($(s)).backgroundColor==='rgba(0, 0, 0, 0)')""")
    shot('neutral')
    ev('back()')
    page.fill('footer textarea','草稿')
    click('menu')
    assert ev("!$('#drawerWork .hasActivity')")
    ev('back()')
    put('整理今天的数据','send')
    assert ev("sent[0].payload.model==='gpt-6.3-astra'")
    put('整理表格')
    put('先核对示例')
    control('first')
    assert ev("sent.length===1&&localEntry().queued[0].text==='先核对示例'")
    click('newTask')
    assert ev("$('header .model span').textContent==='6.3-Astra'&&$('.runCount').textContent==='1'")
    shot('chat')
    click('menu')
    assert ev("!!$('#drawerWork .hasActivity')")
    shot('active')
    ev('back()')
    page.fill('footer textarea','别的对话草稿')
    finish(0)
    page.wait_for_function('sent.length===2')
    assert ev("sent[1].payload.input.at(-1).content==='先核对示例'&&$('.compose textarea').value==='别的对话草稿'")
    ev("navigate(false,0)")
    click('stop')
    assert ev("sent.length===2&&library[0].queued.length===1&&library[0].queuePaused")
    page.reload()
    ev("navigate(false,0)")
    assert ev("sent.length===0&&library[0].queued.length===1")
    control('remove')
    ev('navigate(true)')
    catalog()
    click('host:linux');click('create:0')
    put('检查项目进度','send')
    run=last('send')['submission']
    event('thread',id='a',submission=run)
    put('检查项目中各个模块，并给出建议')
    put('先关注手机版本')
    page.fill('footer textarea','另外还有一件事')
    shot('queue')
    control('steer')
    steer=last('steer')
    assert steer['threadId']=='a' and steer['submission']==run
    event('steerResult',accepted=True,submission=run,request=steer['request']+1,threadId='a')
    assert ev("selected.queued.length===2")
    event('steerResult',accepted=True,submission=run,request=steer['request'],threadId='a')
    assert ev("selected.queued.length===1&&selected.busy")
    click('navigateBack');click('create:1')
    page.fill('footer textarea','新项目')
    event('done',submission=run,threadId='a')
    follow=last('send')
    assert follow['threadId']=='a' and follow['text']=='先关注手机版本' and follow['submission']!=run
    event('done',submission=run,threadId='a')
    assert ev("requests.filter(r=>r.payload?.op==='send').length===2&&$('.compose textarea').value==='新项目'")
    ev("choose(byThread(selected,'a'))")
    assert page.input_value('footer textarea')=='另外还有一件事'
    put('确认失败应暂停')
    control('steer')
    event('steerResult',accepted=False,submission=follow['submission'],request=last('steer')['request'],threadId='a')
    event('done',submission=follow['submission'],threadId='a')
    assert ev("!selected.busy&&selected.queued.length===1&&requests.filter(r=>r.payload?.op==='send').length===2")
    control('send')
    put('断线时不能重发')
    ev("receive('offline','断开');window.dispatchEvent(new Event('online'))")
    catalog()
    assert ev("requests.filter(r=>r.payload?.op==='send').length===3")
    assert not errors,errors
    print(width,'PASS neutral and active drawer, local queue, stop, reload, remote FIFO, steer, rejection, offline isolation')

if __name__=='__main__':
    with sync_playwright() as pw:
        b=pw.chromium.launch(channel=os.getenv('NEXUS_BROWSER'))
        for width in (384,320,430):
            with b.new_page(viewport=dict(width=width,height=794),has_touch=True,reduced_motion='reduce') as p:
                check(p,width)
