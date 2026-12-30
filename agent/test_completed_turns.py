"""Test turn status, duration, live message boundaries and recovery without any model."""
import asyncio
import json
from nexus import Agent
from mock_phone import Phone


async def test():
    phone = Phone()
    agent = Agent(None, phone)
    def turn(key, status, phase="final_answer", **times):
        return dict(id=key, status=status, items=[
            dict(type='userMessage',content=[dict(type='text',text='问题')]),
            dict(type='agentMessage',phase='commentary',text='开始检查'),
            dict(type='commandExecution',id='cmd',command='ls',exitCode=0),
            dict(type='agentMessage',phase=phase,text='结果')], **times)
    turns = [turn('ok','completed',durationMs=310150),
             turn('fallback','completed',startedAt=100,completedAt=105),
             turn('stopped','interrupted'),turn('failed','failed'),
             turn('live','inProgress'),turn('no-final','completed',phase='commentary')]
    await agent.history(('test',None,None),dict(data=turns))
    rows=json.loads(''.join(m['chunk'] for m in phone.log))
    assert {r['turn']:r['durationMs'] for r in rows if r.get('completed')}=={'ok':310150,'fallback':5000}
    assert all(r.get('phase')=='final_answer' for r in rows if r.get('completed'))
    print('PASS completed history only, elapsed time, fallback, errors, interrupted and live history')

    agent.text='question'
    agent.thread='test'
    agent.turn='turn-1'
    agent.operation='send'
    agent.workdir=agent.cwd
    agent.last=dict(answer='',events=[])
    async def event(method,**data):
        await agent.codex(dict(method=method, params=dict(threadId='test',turnId='turn-1',**data)))
    await event('item/agentMessage/delta',itemId='a',delta='检查🌊')
    await event('item/completed',item=dict(type='agentMessage',id='a',phase='commentary',text='检查🌊'))
    await event('item/completed',item=dict(type='commandExecution',id='cmd',command='ls',exitCode=0))
    await event('item/agentMessage/delta',itemId='b',delta='最终')
    await event('item/agentMessage/delta',itemId='b',delta='结论')
    await event('item/completed',item=dict(type='agentMessage',id='b',phase='final_answer',text='最终结论'))
    await event('turn/completed',turn=dict(id='turn-1',status='completed',durationMs=12000))
    assert phone.log[-1]['type']=='done' and phone.log[-1]['durationMs']==12000
    snapshot=agent.last
    assert snapshot['turnId']=='turn-1' and snapshot['phase']=='final_answer' and snapshot['durationMs']==12000
    assert snapshot['answer']=='检查🌊最终结论'
    assert snapshot['answerStart']==snapshot['events'][0]['at']==4
    agent.record_answer('new','x'*64001,False)
    assert len(snapshot['answer'])==64000 and snapshot['answerStart']==0 and not snapshot['events']
    print('PASS completed message, UTF-16 offsets, reconnect snapshot and truncation')


if __name__=='__main__':
    asyncio.run(test())
