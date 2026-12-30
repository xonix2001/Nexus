"""Project catalog helpers shared by both agents, and the SSH metadata exporter."""
import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
import sys

def folder_name(value):
    """One visible, portable directory component. Never interpret a phone path."""
    return (isinstance(value,str) and 0<len(value)<=120 and value==value.strip()
            and not value.startswith('.') and not value.endswith('.')
            and not re.search(r'[\x00-\x1f\x7f<>:"/\\|?*\ud800-\udfff]',value)
            and not re.fullmatch(r'(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])',value.split('.')[0].rstrip()))

def visible_folder(path):
    info=path.lstat()
    return stat.S_ISDIR(info.st_mode) and not getattr(info,'st_file_attributes',0) & (
        stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)

def project_folder(workspace,msg):
    root=msg.get('root','workspace')
    parts=msg.get('parts',[])
    if root not in ('workspace','home') or not isinstance(parts,list) or len(parts)>40:
        raise ValueError('请重新选择项目位置')
    base=Path(workspace if root=='workspace' else Path.home()).resolve(strict=True)
    path=base
    for part in parts:
        if not folder_name(part) or not visible_folder(path/part):
            raise ValueError('只能选择普通文件夹')
        path=path/part
    if not path.is_dir() or path.resolve(strict=True)!=path:
        raise ValueError('文件夹已变化，请重新选择')
    return path

def browse_folders(workspace,msg):
    path=project_folder(workspace,msg)
    offset=msg.get('offset',0)
    if type(offset)!=int or offset<0:
        raise ValueError('请重新选择文件夹')
    names=[]
    for child in path.iterdir():
        try:
            if folder_name(child.name) and visible_folder(child):
                names.append(child.name)
        except OSError:
            continue
    names.sort(key=str.casefold)
    return dict(path=str(path),folders=names[offset:offset+100],more=len(names)>offset+100)

def prepare_project(workspace,msg):
    """Return (path, identity). Only an explicit new-folder request may create one."""
    parent=project_folder(workspace,msg)
    if msg.get('existing') is True:
        if not msg.get('parts'):
            raise ValueError('请选择一个子文件夹')
        return parent,None
    name=msg.get('name')
    if not folder_name(name):
        raise ValueError('请输入有效的项目名称，不含路径或特殊字符')
    path=parent/name
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError('已存在同名文件或文件夹。可选择打开已有文件夹。') from None
    return path,path.lstat()

def rollback_folder(path,created):
    # Never remove an existing, replaced, or non-empty directory.
    if created:
        try:
            if os.path.samestat(path.lstat(),created):
                path.rmdir()
        except OSError:
            pass

def desktop_state():
    home=Path(os.getenv('CODEX_HOME') or Path.home()/'.codex')
    database=home/'.codex-global-state.sqlite'
    if database.is_file():
        keys=('local-projects','remote-projects','project-order','thread-project-assignments',
              'projectless-thread-ids','app-server-project-id-by-legacy-project-id-by-host')
        try:
            with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True,timeout=.3)) as db:
                query="SELECT key,value FROM settings WHERE scope='global' AND key IN (?,?,?,?,?,?)"
                return {k:json.loads(v) for k,v in db.execute(query,keys)}
        except (sqlite3.Error,ValueError):
            # Never overwrite an SSH snapshot with stale JSON during a database lock.
            return {}
    try:
        return json.loads((home/'.codex-global-state.json').read_text(encoding='utf8'))
    except (OSError,ValueError):
        return {}

def snapshot(state,alias):
    host='remote-ssh-discovered:'+alias
    projects=[dict(id=p['id'],name=p.get('label') or p['remotePath'],cwd=p['remotePath'])
              for p in state.get('remote-projects',[]) if p['hostId']==host]
    order={key:i for i,key in enumerate(state.get('project-order',[]))}
    projects.sort(key=lambda p:order.get(p['id'],len(order)))
    assignments={tid:a['projectId'] for tid,a in state.get('thread-project-assignments',{}).items()
                 if a.get('hostId')==host and a['projectId'] in {p['id'] for p in projects}}
    return json.dumps(dict(projects=projects,assignments=assignments))

if __name__=='__main__':
    state=desktop_state()
    if 'remote-projects' not in state:raise SystemExit('Codex remote projects unavailable')
    print(snapshot(state,sys.argv[1]))
