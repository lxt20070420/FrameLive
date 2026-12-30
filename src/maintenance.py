"""FrameLive checkout maintenance. This entry point also runs before Qt is installed."""
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime

BRANCH = 'mac'
ROOT = (Path(sys.executable).resolve().parents[3] if getattr(sys,'frozen',False)
        else Path(__file__).resolve().parents[1])
LOCAL = ROOT / '.framelive'
PREFS = LOCAL / 'sync.json'
LOG = LOCAL / 'maintenance.log'
PYTHON = ROOT / '.venv-mac/bin/python'


def prefs():
    try:
        data=json.loads(PREFS.read_text('utf8'))
        if isinstance(data,dict):
            return dict(pull=data.get('pull') is True)
    except (ValueError,OSError):
        pass
    return dict(pull=False)


def save_prefs(pull):
    LOCAL.mkdir(exist_ok=True)
    temp=PREFS.with_suffix('.tmp')
    temp.write_text(json.dumps(dict(pull=pull)),encoding='utf8')
    os.replace(temp,PREFS)


def log(message):
    LOCAL.mkdir(exist_ok=True)
    if LOG.exists() and LOG.stat().st_size>256_000:
        LOG.replace(LOG.with_suffix('.old'))
    line=f'{datetime.now():%m-%d %H:%M}  {message}'
    with LOG.open('a',encoding='utf8') as out:
        print(line,file=out)
    if sys.stdout:print(line,flush=True)


@contextlib.contextmanager
def exclusive():
    LOCAL.mkdir(exist_ok=True)
    with (LOCAL/'update.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:raise RuntimeError('另一项维护任务正在运行，请稍后重试。') from None
        yield


def tools_env():
    env=os.environ.copy()
    folders=[Path('/opt/homebrew/bin'),Path('/usr/local/bin')]
    env['PATH']=os.pathsep.join([*(str(p) for p in folders if p.is_dir()),env['PATH']])
    env.update(GIT_TERMINAL_PROMPT='0',GCM_INTERACTIVE='never',GH_PROMPT_DISABLED='1',
               GH_NO_UPDATE_NOTIFIER='1',GH_PAGER='cat',PYTHONUTF8='1')
    return env


def run(*args,timeout=120):
    env=tools_env()
    if args[0] in ('git','gh') and 'HTTPS_PROXY' not in env:
        proxy=urllib.request.getproxies().get('https')
        if proxy and not urllib.request.proxy_bypass('github.com'):
            env['HTTPS_PROXY']=proxy
    exe=shutil.which(str(args[0]),path=env['PATH'])
    if not exe:raise RuntimeError(f'未找到 {args[0]}，请先安装。')
    result=subprocess.run([exe,*args[1:]],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    text=result.stdout.decode('utf8','replace').replace('\r\r\n','\n').strip()
    if result.returncode:
        text=result.stderr.decode('utf8','replace').strip() or text
        error=re.sub(r'https://[^/\s]*@','https://',text)
        raise RuntimeError(error[-900:] or f'{args[0]} 退出码 {result.returncode}')
    return text


def git(*args,timeout=120):
    return run('git','-c','core.quotepath=false','-c','credential.helper=',
               '-c','credential.helper=!gh auth git-credential',*args,timeout=timeout)


def repository():
    if not (ROOT/'.git').exists():
        raise RuntimeError('此目录没有 Git 记录。请用 Git 克隆仓库，勿使用 ZIP 下载。')
    if git('branch','--show-current')!=BRANCH:
        raise RuntimeError(f'仅同步 {BRANCH} 分支，请先检查当前分支。')
    url=git('remote','get-url','origin')
    match=re.fullmatch(r'https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?',url)
    if not match:
        raise RuntimeError('请使用 GitHub 仓库的 HTTPS 地址。')
    return match[1]


def status():
    name=repository()
    changes=git('status','--porcelain','--untracked-files=normal')
    head=git('rev-parse','--short','HEAD')
    summary=f'{name}  ·  {BRANCH}  ·  {head}'
    if git('branch','--remotes','--list',f'origin/{BRANCH}'):
        ahead,behind=git('rev-list','--left-right','--count',f'HEAD...origin/{BRANCH}').split()
        summary+=f'  ·  本地领先 {ahead}  ·  待拉取 {behind}'
    return summary+'\n'+(changes or '工作区没有未提交改动')


def fetch():
    name=repository()
    if name.casefold()!='lxt20070420/framelive':
        info=json.loads(run('gh','api','repos/'+name,'--jq','{private,full_name}',timeout=30))
        if not info['private'] or info['full_name'].casefold()!=name.casefold():
            raise RuntimeError('只允许同步 FrameLive 官方仓库或已确认的私有仓库。')
    git('fetch','--no-tags','origin',f'refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}',timeout=300)


def sync(action,report=log):
    if action not in ('check','pull'):raise ValueError(action)
    report(f'正在检查 GitHub 仓库的 {BRANCH} 分支…')
    fetch()
    if action=='check':return status()
    ahead,behind=map(int,git('rev-list','--left-right','--count',f'HEAD...origin/{BRANCH}').split())
    if ahead and behind:raise RuntimeError('本地和远端历史已分叉，未覆盖文件。旧版用户请保留原目录并重新克隆。')
    if not behind:return '本地已是最新版本。' if not ahead else f'本地领先 {ahead} 个提交。'
    if git('status','--porcelain','--untracked-files=normal'):
        raise RuntimeError('存在本地改动，已保留。请先提交或暂存改动并清理工作区。')
    git('merge','--ff-only','--no-overwrite-ignore',f'origin/{BRANCH}')
    return f'已拉取 {behind} 个提交。请重新启动面板，启动脚本会检查依赖。'


def main(task):
    if task=='start' and prefs()['pull']:
        with exclusive():log(sync('pull'))


def on_exit(task):
    env=tools_env()
    env['PYINSTALLER_RESET_ENVIRONMENT']='1'
    if task in ('repair','restart'):
        subprocess.Popen([str(PYTHON),'-B','src/maintenance.py','reopen',str(os.getpid()),task],
                         cwd=ROOT,env=env,start_new_session=True)


def reopen(pid,task):
    import time
    for _ in range(300):
        try:os.kill(pid,0)
        except ProcessLookupError:break
        time.sleep(.1)
    else:raise RuntimeError('面板尚未退出，未修改依赖。')
    args=['/bin/bash','./MacBook启动.command']
    if task=='repair':args.append('--repair')
    subprocess.run(args,cwd=ROOT,check=True)


if __name__=='__main__':
    try:
        if sys.argv[1]=='reopen':reopen(int(sys.argv[2]),sys.argv[3])
        else:main(sys.argv[1])
    except Exception as exc:
        log('维护失败 · '+str(exc))
        sys.exit(1)
