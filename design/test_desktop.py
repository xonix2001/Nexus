"""Exercise the mobile desktop view without touching any personal workspaces."""
from pathlib import Path
import os
import json
from playwright.sync_api import sync_playwright
from test_workspace import BASE, MOCK


def run(browser,width):
    page=browser.new_page(viewport=dict(width=width,height=810),has_touch=True,reduced_motion="reduce")
    page.set_default_timeout(3300)
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.add_init_script(MOCK)
    page.goto((BASE/os.getenv("NEXUS_PREVIEW","index.html")).as_uri())
    ev=page.evaluate
    def tap(a):
        page.locator('[data-a="'+a+'"]:visible').last.tap()

    def emit(kind,**p):
        ev("payload=>onRemote({id:'default',session:'test',payload})",dict(type=kind,threadId="sample",**p))
        assert not errors,errors

    ev("""navigate(true)
    onRemote({type:'devices',devices:[{id:'default',session:'test'}]})""")
    emit("list",threads=[dict(id="sample",title="旅行相册")],device="PC",projects=[],capabilities=dict(parallel=True))
    ev("choose(hosts.get('default').panes.codex);openThread(selected,selected.threads[0])")
    assert ev("requests.some(r=>r.payload?.op==='history'&&r.payload.watch)")
    state=dict(turnId="t",connected=True,steps=[dict(step="布局",status="completed"),
        dict(step="封面",status="inProgress"),dict(step="预览",status="pending")],
        questions=[dict(id=0,questions=[dict(question="位置",options=[dict(label="左上角"),dict(label="右上角")]),
            dict(question="标题")])])
    emit("desktopState",**state)
    photos=ev("fixturePhotos().map(s=>s.split(',')[1])")
    rows=[dict(role="user",turn="t",text="旅行相册")]
    for i,picture in enumerate(photos):
        rows.append(dict(role="activity",turn="t",event=dict(kind="imageView",id=str(i),preview=picture)))
    emit("history",first=True,chunk=json.dumps(rows),version="v1")
    assert page.locator(".rtSteps .current").inner_text()=="封面"
    assert page.locator(".stepPhotos img").count()==4 and ev("main.scrollWidth<=main.clientWidth+1")
    page.locator(".stepPhotos img").first.tap()
    tap("nextPhoto")
    tap("zoomIn")
    assert page.inner_text("#photoPosition")=="2 / 4"
    page.locator(".closePreview").tap()
    tap("rt.questions")
    tap("rt.option:0:0")
    page.locator(".rtReply").last.fill("海风")
    emit("desktopState",**state)
    tap("rt.answer")
    assert ev("requests.at(-1).payload")==dict(op="desktopAnswer",id=0,turnId="t",threadId="sample",answers=["左上角","海风"])
    emit("desktopState",turnId="t",connected=True)
    assert not page.locator(".rtBanner.ask").count()
    assert "已完成 4 项操作" in page.inner_text("main")
    emit("desktopState")
    rows.append(dict(role="assistant",text="完成",completed=True,turn="t"))
    ev("selected.checking=true")
    emit("history",first=True,chunk=json.dumps(rows),version="v2")
    assert not page.locator(".rtSteps").count()
    assert page.locator(".turnProcess:not([open])+.stepPhotos img").count()==4
    text="### 界面\n\n![图一](a.png)\n\n![图二](b.png)\n\n### 结果"
    inline=[dict(id=str(i),kind="imageView",inline=True,src=src,
                 at=text.index(src)+len(src)+1,preview=photos[i]) for i,src in enumerate(("a.png","b.png"))]
    ev("selected.checking=true")
    emit("history",first=True,chunk=json.dumps([dict(role="assistant",turn="reply",
         text=text,completed=True,events=inline)]),version="v3")
    page.wait_for_function("() => [...main.querySelectorAll('.inlinePreview img')].filter(i=>i.naturalWidth>0).length===2")
    assert not page.locator(".missingPreview,.stepPhotos").count()
    assert ev("main.querySelectorAll('h3')[1].getBoundingClientRect().top >= main.querySelectorAll('.inlinePreview img')[1].getBoundingClientRect().bottom")
    page.locator(".inlinePreview img").first.tap()
    tap("nextPhoto")
    assert page.inner_text("#photoPosition")=="2 / 2"
    page.locator(".closePreview").tap()
    assert ev("() => answerText({text:'![test](a.png)',previewSources:['a.png'],previews:[fixturePhotos()[0].split(',')[1]]}).includes('inlinePreview')")
    assert not ev("() => answerText({text:'![test](https://example.org/a.png)'}).includes('<img')")
    print("PASS two inline screenshots, placement before next heading, zoom, live image and remote URL rejection")
    assert not errors,errors
    page.close()
    print("PASS",width,"desktop answer, steps, activity count, gallery, zoom, completed turn")


if __name__=="__main__":
    with sync_playwright() as pw:
        with pw.chromium.launch(channel=os.getenv("NEXUS_BROWSER")) as browser:
            for w in (320,390,430,768):run(browser,w)
