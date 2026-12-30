"""同济 AGI Notebook Lab 单任务运行器。默认仅查询状态。"""
import argparse
from contextlib import contextmanager, nullcontext
import json
import warnings
import getpass
import base64
import hashlib
import os
import re
import signal
import sys
import time
import uuid
from pathlib import Path

from playwright.sync_api import sync_playwright, Error as BrowserError

PORTAL = 'https://agi.tongji.edu.cn/model-training/notebook'
BRIDGE = r'''// Runs inside this task's JupyterLab page. Browser session credentials stay there.
async ({base, op, route, method, body, kernel, code, id}) => {
  if (location.origin !== 'https://agi.tongji.edu.cn' ||
      !location.pathname.startsWith(base + 'lab')) throw Error('Unexpected Lab URL');
  const api = base + 'api/';
  if (op === 'rest') {
    const headers = {Accept: 'application/json'};
    if (method !== 'GET') {
      // Jupyter/Tornado's standard same-origin CSRF protection.
      const csrf = document.cookie.split(/;\s*/).find(x => x.startsWith('_xsrf='));
      if (!csrf) throw Error('No Jupyter XSRF cookie');
      headers['X-XSRFToken'] = decodeURIComponent(csrf.slice(6));
      if (body) headers['Content-Type'] = 'application/json';
    }
    const r = await fetch(api + route, {method, headers, credentials:'same-origin',
      redirect:'error', signal:AbortSignal.timeout(30000),
      body: body ? JSON.stringify(body) : undefined});
    if (!r.ok) throw Error(method+' '+route.split('?')[0]+' HTTP '+r.status);
    return r.status === 204 ? null : r.json();
  }
  if (op === 'start') {
    const session = crypto.randomUUID();
    const socket = new WebSocket('wss://' + location.host + api + 'kernels/' +
                                encodeURIComponent(kernel) + '/channels?session_id=' + session);
    const job = window.__tongjiTraining = {id, socket, logs:[], idle:false, ok:false, error:''};
    socket.onopen = () => socket.send(JSON.stringify({
      header:{msg_id:id,username:'agent',session,date:new Date().toISOString(),
              msg_type:'execute_request',version:'5.3'},
      channel:'shell',metadata:{},parent_header:{},buffers:[],
      content:{code,silent:false,store_history:false,user_expressions:{},
               allow_stdin:false,stop_on_error:true}
    }));
    socket.onerror = () => {job.error='WebSocket connection failed'};
    socket.onclose = () => {
      if (!(job.idle && job.ok) && !job.error) job.error='WebSocket closed before completion';
    };
    socket.onmessage = ev => {
      if (typeof ev.data !== 'string') return; // ignore binary widget/display messages
      const m = JSON.parse(ev.data);
      if (m.parent_header?.msg_id !== id) return;
      const kind = m.header.msg_type, c = m.content;
      if (kind === 'stream') job.logs.push(c.text);
      if (kind === 'status' && c.execution_state === 'idle') job.idle = true;
      if (kind === 'execute_reply' && c.status === 'ok') job.ok = true;
      if (kind === 'error' || (kind === 'execute_reply' && c.status !== 'ok'))
        job.error = (c.ename || 'Execution error') + ': ' + (c.evalue || c.status);
    };
    return;
  }
  const job = window.__tongjiTraining;
  if (!job || job.id !== id) throw Error('Training page changed');
  if (op === 'poll') return {done:job.idle && job.ok, error:job.error, logs:job.logs.splice(0)};
  if (op === 'close') {job.socket.close(); delete window.__tongjiTraining;}
}'''

EXAMPLE = '''import os
import torch

assert torch.cuda.is_available(), '未获得加速卡'
print('Device',torch.cuda.get_device_name(0),flush=True)
torch.manual_seed(21)
x = torch.randn(256, 8, device='cuda')
y = (x[:,0] - x[:,1] > 0).long()
model = torch.nn.Sequential(torch.nn.Linear(8,16),torch.nn.ReLU(),torch.nn.Linear(16,2)).cuda()
optimizer = torch.optim.AdamW(model.parameters(),lr=0.02)
for i in range(31):
    optimizer.zero_grad()
    loss = torch.nn.functional.cross_entropy(model(x),y)
    loss.backward()
    optimizer.step()
    if i % 10 == 0:
        print('step',i,'loss',loss.item(),loss.device,flush=True)
torch.save(model.state_dict(),os.environ['TONGJI_OUTPUT'])'''


def log(*args):
    print(*args, flush=True)


def button(el, label):
    return el.get_by_role('button', name=label, exact=True)


IAM = 'https://iam.tongji.edu.cn'
IAM_PAGE = IAM+'/idp/authcenter/ActionAuthChain'
STATE = Path(os.environ.get('LOCALAPPDATA',Path.home()))/'TongjiNotebookAgent'/'agi-session.bin'


def protect_state(ctx, page=None):
    import win32crypt
    # Only the AGI application session, never the university identity provider.
    state = ctx.storage_state(indexed_db=True)
    state['cookies'] = [item for item in state['cookies']
                        if item['domain'].lstrip('.')=='agi.tongji.edu.cn' and not item['path'].startswith('/nb/')]
    state['origins'] = [item for item in state['origins']
                        if item['origin']=='https://agi.tongji.edu.cn']
    if page is not None:
        state['tab'] = page.evaluate("""() => {
          if (location.origin!=='https://agi.tongji.edu.cn' || location.pathname!=='/model-training/notebook')
            throw Error('Unexpected site');
          return Object.fromEntries(Object.entries(window.sessionStorage));
        }""")
    encrypted = win32crypt.CryptProtectData(json.dumps(state).encode(), 'Tongji AGI', None,None,None,1)
    STATE.parent.mkdir(parents=True,exist_ok=True)
    tmp = STATE.with_suffix('.'+uuid.uuid4().hex+'.tmp')
    tmp.write_bytes(encrypted)
    tmp.replace(STATE)


def recall_state():
    if not STATE.is_file():
        return None
    import win32crypt
    return json.loads(win32crypt.CryptUnprotectData(STATE.read_bytes(),None,None,None,1)[1])


def password_login(page):
    # Use the ordinary interactive form once, with no tracing or password arguments.
    if not sys.stdin.isatty() or os.environ.get('DEBUG') or os.environ.get('PWDEBUG'):
        raise RuntimeError('请使用交互终端并关闭 DEBUG、PWDEBUG 后再试。')
    def fields():
        if page.url.split('?')[0]!=IAM_PAGE:
            raise RuntimeError('不在同济统一身份认证页面，取消输入。')
        form=page.locator('form#authen1Form:visible')
        if form.count()!=1 or not form.evaluate("""f=>{
            const u=new URL(f.action);
            return f.method.toLowerCase()==='post' && u.origin==='https://iam.tongji.edu.cn'
                && u.pathname==='/idp/AuthnEngine';
        }"""):
            raise RuntimeError('统一认证表单已改变，取消输入。')
        return form
    fields()
    user=input('同济工号/学号：').strip()
    if not user:
        raise RuntimeError('登录已取消')
    with warnings.catch_warnings():
        warnings.simplefilter('error',getpass.GetPassWarning)
        secret=getpass.getpass('同济密码（隐藏输入，仅提交一次）：')
    if not secret:
        raise RuntimeError('登录已取消')
    try:
        fields().locator('input[name="j_username"]:visible').fill(user)
        fields().locator('input[name="j_password"][type=password]:visible').fill(secret)
        button(fields(),'登录').click()
    finally:
        del secret


def wait_login(page, opts):
    if page.url.split('?')[0] != PORTAL:
        page.goto(PORTAL, wait_until='domcontentloaded', timeout=60000)
    end = time.monotonic()+(30 if opts.headless else opts.login_timeout)
    clicked = submitted = notified = False
    while time.monotonic() < end:
        url = page.url.split('?')[0]
        if url==PORTAL and button(page,'创建任务').is_visible():
            if opts.remember:
                protect_state(page.context,page)
            return
        if url=='https://agi.tongji.edu.cn/login' and not clicked:
            sso=page.get_by_role('button',name=re.compile(r'^统一身份认证登录'))
            if sso.is_visible():
                clicked=True
                sso.click()
                continue
        if url==IAM_PAGE and not submitted and page.locator('form#authen1Form:visible').count():
            if opts.ask_login:
                submitted=True
                password_login(page)
                end=time.monotonic()+(25 if opts.headless else opts.login_timeout)
                continue
            if opts.headless:
                raise RuntimeError('登录已失效。请运行 python tongji.py status --remember 或使用 --ask-login。')
        if not opts.headless and not notified and url!=PORTAL:
            log('请在同济统一认证窗口完成登录或额外验证。')
            notified=True
        if url.startswith('https://agi.tongji.edu.cn/') and url!=PORTAL and (
                page.get_by_role('button',name='账号与个人信息').is_visible()):
            page.goto(PORTAL,wait_until='domcontentloaded')
        page.wait_for_timeout(600)
    raise TimeoutError('未完成认证，请使用有界面模式检查登录、验证码或二次验证。')


def task_row(page, opts):
    row = page.get_by_role('row').filter(
        has=page.get_by_text(opts.task, exact=True)).filter(
        has=page.get_by_text(opts.instance, exact=True))
    row.wait_for(state='visible', timeout=12000)
    if row.count() != 1:
        raise RuntimeError('任务或实例 ID 不唯一')
    return row


def stopped(row):
    return button(row, '启动').is_visible() and bool(
        re.search('已销毁|已停止', row.inner_text()))


def started_at(row):
    times = re.findall(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d', row.inner_text())
    return times[1] if len(times) >= 2 else None


def start(page, row, opts):
    log('提交启动，等待实例运行')
    button(row,'启动').click(timeout=8000)
    deadline = time.monotonic()+opts.start_timeout
    while time.monotonic()<deadline:
        if button(row,'JupyterLab').is_visible() and '运行中' in row.inner_text():
            return started_at(row)
        if page.get_by_role('dialog').is_visible():
            raise RuntimeError('平台要求额外确认，没有变更资源包或付费选项')
        page.wait_for_timeout(1800)
        button(page,'刷新').click(timeout=5000)
    raise TimeoutError('实例启动超时')


def release(page, opts, stamp, previous):
    # Start with a fresh list, including after failed navigation or lost WebSocket.
    log('正在释放本次实例…')
    for attempt in range(3):
        try:
            page.goto(PORTAL, wait_until='domcontentloaded', timeout=25000)
            row = task_row(page,opts)
            if stopped(row):
                if stamp or attempt > 0:
                    log('已确认停止，平台显示启动按钮。')
                    return
                page.wait_for_timeout(2000)
                continue
            if stamp and started_at(row) != stamp:
                raise RuntimeError('实例启动时间已改变，拒绝停止其他会话')
            if not stamp and previous and started_at(row) == previous:
                page.wait_for_timeout(2000)
                continue
            button(row,'停止').click(timeout=10000)
            dialog = page.get_by_role('dialog',name='停止 NoteBook')
            dialog.get_by_text(opts.task,exact=False).first.wait_for(timeout=5000)
            direct = dialog.get_by_role('radio',name=re.compile('^直接停止'))
            if not direct.is_checked():
                dialog.get_by_text('直接停止',exact=True).click()
            if not direct.is_checked():
                raise RuntimeError('未能选择直接停止')
            button(dialog,'确认停止').click(timeout=5000)
            dialog.wait_for(state='hidden',timeout=10000)
            for _ in range(12):
                page.wait_for_timeout(1200)
                if stopped(row):
                    log('已确认停止，显卡已释放。')
                    return
                button(page,'刷新').click(timeout=5000)
        except BrowserError as e:
            log('停止状态待核实，重试',attempt+1,type(e).__name__)
    raise RuntimeError('无法确认自动停机，请立即检查 '+PORTAL)


def open_lab(page, row, base):
    with page.context.expect_page(timeout=30000) as opened:
        button(row,'JupyterLab').click()
    lab = opened.value
    lab.wait_for_url(re.compile(r'^https://agi\.tongji\.edu\.cn'+re.escape(base)+r'lab(?:[/?#]|$)'),
                     wait_until='domcontentloaded', timeout=60000)
    lab.get_by_role('menuitem',name='Kernel',exact=True).first.wait_for(timeout=60000)
    return lab


def upload_data(page, opts):
    # The portal's file picker reads the original binary file from disk.
    # Stage it under a random name so no existing user file is overwritten.
    import tempfile
    import shutil
    button(page,'我的文件').click()
    page.get_by_role('heading',name='我的文件',level=1).wait_for()
    upload=button(page,'上传文件')
    upload.wait_for()
    if not page.url.startswith('https://agi.tongji.edu.cn/'):
        raise RuntimeError('拒绝向其他站点上传文件')
    def stored():
        return page.get_by_role('row').filter(has_text=opts.remote_data).first.is_visible()
    if stored():
        raise RuntimeError('目标文件已存在')
    log('上传至 ~/my-files/'+opts.remote_data,opts.data.stat().st_size,'bytes')
    log('本地 SHA256',opts.digest)
    with tempfile.TemporaryDirectory(prefix='tongji-data-') as temp:
        staged=Path(temp)/opts.remote_data
        try:
            os.link(opts.data.resolve(),staged)
        except OSError:
            shutil.copyfile(opts.data,staged)
        upload.click()
        dialog=page.get_by_role('dialog',name='上传文件到 my-files',exact=True)
        dialog.wait_for(state='visible')
        picker=dialog.locator('input[type=file]:not([webkitdirectory])')
        if not page.url.startswith('https://agi.tongji.edu.cn/'):
            raise RuntimeError('上传页面发生改变')
        picker.set_input_files(str(staged),timeout=60000)
        end=time.monotonic()+opts.upload_timeout
        submitted=False
        while not stored():
            submit=button(dialog,'开始上传')
            if not submitted and submit.is_visible() and submit.is_enabled():
                submit.click()
                submitted=True
            if dialog.get_by_text('上传成功',exact=True).first.is_visible():
                break
            if time.monotonic()>=end:
                raise TimeoutError('未确认上传成功，未启动 GPU。请查看“我的文件”。')
            if page.get_by_text(re.compile(r'上传失败|空间不足|超出配额|文件过大|不支持该文件')).first.is_visible():
                raise RuntimeError('平台报告上传失败，未启动 GPU。')
            page.wait_for_timeout(700)
        page.reload(wait_until='domcontentloaded')
        page.get_by_role('row').filter(has_text=opts.remote_data).first.wait_for(timeout=20000)
    log('已重新加载并确认云端文件。复用参数：--remote-data',opts.remote_data,'--digest',opts.digest)


def check_data(opts):
    if opts.data:
        if not opts.data.is_file() or opts.data.is_symlink() or not opts.data.stat().st_size:
            raise ValueError('请指定普通的非空文件')
        with opts.data.open('rb') as src:
            opts.digest = hashlib.file_digest(src, 'sha256').hexdigest()
        opts.remote_data = 'tj-'+uuid.uuid4().hex[:12]+('.tar'+opts.data.suffix if opts.data.name.lower().endswith(('.tar.gz','.tar.bz2','.tar.xz')) else opts.data.suffix[-32:])
        if not re.fullmatch(r'[a-zA-Z0-9_.-]+',opts.remote_data):
            opts.remote_data = 'tj-'+uuid.uuid4().hex[:12]+'.bin'
    if opts.remote_data:
        if opts.remote_data in ('.','..') or any(c in opts.remote_data for c in ('/',chr(92),chr(0),'\n','\r')):
            raise ValueError('只接受 my-files 目录下的单个文件名')
    if opts.digest and not re.fullmatch('[a-f0-9]{64}',opts.digest):
        raise ValueError('请使用小写 SHA-256 摘要')


def prepare_data(opts):
    if not opts.remote_data:
        return ''
    return f"""
data_root=(Path.home()/'my-files').resolve()
data_file=(data_root/{opts.remote_data!r}).resolve(strict=True)
if data_file.parent!=data_root or not data_file.is_file():
    raise ValueError('数据文件路径不符合要求')
hasher=hashlib.sha256()
with data_file.open('rb') as stream:
    for block in iter(lambda:stream.read(4*1024*1024),b''):
        hasher.update(block)
expected={opts.digest!r}
if expected and hasher.hexdigest()!=expected:
    raise IOError('训练数据校验失败')
print("DATA",data_file.name,data_file.stat().st_size,"bytes SHA256",hasher.hexdigest(),flush=True)
os.environ['TONGJI_DATA']=str(data_file)
"""


def train(lab, opts, base, source):
    def call(op, **kwargs):
        return lab.evaluate(BRIDGE,dict(op=op, base=base, **kwargs))

    def api(method,route,body=None):
        return call('rest',method=method,route=route,body=body)

    name = api('GET','kernelspecs')['default']
    log('Jupyter 会话已授权，内核',name)
    tag = 'pw-'+uuid.uuid4().hex[:12]
    dest = 'code/'+tag+'.py'
    output = 'output/'+tag+'.pt'
    log('上传至',dest,'，结果路径',output)
    api('PUT','contents/'+dest,dict(type='file',format='text',content=source))
    kid = api('POST','kernels',dict(name=name))['id']
    route = 'kernels/'+kid
    mid = uuid.uuid4().hex
    try:
        code = f"""import os,runpy,sys,hashlib
from pathlib import Path
os.chdir(Path.home()/'code')
sys.path.insert(0,str(Path.cwd()))
target=Path.home()/{output!r}
os.environ['TONGJI_OUTPUT']=str(target)
{prepare_data(opts)}
sys.argv=[{dest!r}]
_ = runpy.run_path(str(Path.home()/{dest!r}),run_name='__main__')
if target.is_file() and target.stat().st_size <= 16777216:
    print('TONGJI_SHA256',hashlib.sha256(target.read_bytes()).hexdigest(),flush=True)
"""
        call('start',kernel=kid,code=code,id=mid)
        end = time.monotonic()+opts.timeout
        tail = ''
        while True:
            if time.monotonic()>end:
                raise TimeoutError('训练超时')
            state = call('poll',id=mid)
            for line in state['logs']:
                print(line,end='',flush=True)
                tail = (tail+line)[-4096:]
            if state['error']:
                raise RuntimeError(state['error'][:500])
            if state['done']:
                break
            lab.wait_for_timeout(400)
        digest = re.search(r'TONGJI_SHA256 ([0-9a-f]{64})',tail)
        if digest:
            result = api('GET','contents/'+output+'?type=file&format=base64')
            data = base64.b64decode(result['content'])
            if hashlib.sha256(data).hexdigest()!=digest[1]:
                raise IOError('权重校验失败')
            opts.out.mkdir(parents=True, exist_ok=True)
            path = opts.out/(tag+'.pt')
            with path.open('xb') as f:
                f.write(data)
            log('权重校验一致',path,len(data),'bytes')
        elif opts.command == 'smoke':
            raise RuntimeError('未收到测试权重')
        else:
            log('训练完成。未生成小于等于 16 MiB 的 TONGJI_OUTPUT 文件，请在云端 output/ 查看结果。')
    finally:
        try:
            call('close',id=mid)
        finally:
            api('DELETE',route)
            log('测试内核已关闭。')

def parse(argv):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['status','smoke','run','upload'],nargs='?',default='status')
    p.add_argument('--script', type=Path, help='运行一个受信任的独立 Python 文件')
    data=p.add_mutually_exclusive_group()
    data.add_argument('--data',type=Path,help='上传单个数据文件到我的文件')
    data.add_argument('--remote-data',help='复用已上传的 my-files 文件名')
    p.add_argument('--digest',help='复用远程文件时可选的 SHA-256')
    p.add_argument('--upload-timeout',type=int,default=1800)
    p.add_argument('--task',required=True,help='训练工作台中的任务名')
    p.add_argument('--instance',required=True,help='任务名旁显示的实例 ID')
    p.add_argument('--out',type=Path,default=Path.cwd()/'artifacts'/'tongji-gpu')
    p.add_argument('--timeout',type=int,default=1200,help='内核执行时限，单位秒')
    p.add_argument('--start-timeout',type=int,default=120)
    p.add_argument('--login-timeout',type=int,default=300)
    p.add_argument('--remember',action='store_true',help='使用 Windows DPAPI 加密保存平台会话')
    p.add_argument('--ask-login',action='store_true',help='需要时在终端输入学校账号和密码')
    p.add_argument('--headless',action='store_true',help='使用已登录的独立配置')
    o=p.parse_args(argv)
    if (o.command=='run') != bool(o.script):
        p.error('run 需要 --script，其他命令不接受 --script')
    if o.command=='upload' and not o.data:
        p.error('upload 需要 --data')
    if (o.data or o.remote_data) and o.command not in ('run','upload'):
        p.error('仅 run 或 upload 可指定数据文件')
    if o.digest and not o.remote_data:
        p.error('--digest 需与 --remote-data 一起使用')
    if not re.fullmatch('notebook-[a-zA-Z0-9-]+',o.instance) or not o.task.strip():
        p.error('请检查任务名与实例 ID')
    if o.headless and not (o.remember or o.ask_login):
        p.error('无头模式需要 --remember 或 --ask-login')
    if min(o.timeout,o.start_timeout,o.login_timeout,o.upload_timeout) <= 0:
        p.error('时间上限必须为正')
    return o


def run(page, argv):
    opts = parse(argv)
    source = None
    check_data(opts)
    if opts.command in ('run','smoke'):
        path = opts.script
        if path and path.stat().st_size>1024*1024:
            raise ValueError('仅支持 1 MiB 内的单个脚本')
        source = path.read_text(encoding='utf-8-sig') if path else EXAMPLE
        compile(source,str(path or 'smoke.py'),'exec')
    page.set_default_timeout(12000)
    wait_login(page, opts)
    if opts.data:
        upload_data(page,opts)
        if opts.command=='upload':
            return
        page.goto(PORTAL,wait_until='domcontentloaded')
    row = task_row(page,opts)
    log(opts.task,opts.instance,'已停止' if stopped(row) else '运行中或状态待确认')
    if opts.command=='status':
        return
    if not stopped(row):
        raise RuntimeError('拒绝接管未停止的实例')
    previous = started_at(row)
    stamp = None
    lab = None
    base = '/nb/'+opts.instance+'/'
    try:
        stamp = start(page,row,opts)
        log('实例运行中',stamp)
        lab = open_lab(page,row,base)
        train(lab,opts,base,source)
    finally:
        old = signal.signal(signal.SIGINT,signal.SIG_IGN)
        try:
            if page.is_closed():
                page = page.context.new_page()
            release(page,opts,stamp,previous)
        except BaseException:
            log('警告：未确认释放，请立即在平台查看',opts.task,PORTAL)
            raise
        finally:
            signal.signal(signal.SIGINT,old)
            if lab and not lab.is_closed():
                lab.close()


def open_context(browser, remember):
    state=recall_state() if remember else None
    tab=state.pop('tab',{}) if state else {}
    ctx=browser.new_context(storage_state=state)
    if tab:
        ctx.add_init_script("""(() => {
          if (window.top !== window || location.origin !== 'https://agi.tongji.edu.cn'
              || location.pathname !== '/model-training/notebook' || sessionStorage.length) return;
          for (const [k, v] of Object.entries(""" + json.dumps(tab,ensure_ascii=True) + """)) {
            sessionStorage.setItem(k, v);
          }
        })()""")
    return ctx


@contextmanager
def instance_lock(instance):
    """Prevent overlapping starts from multiple local project sessions."""
    import msvcrt
    directory = STATE.parent / 'locks'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(instance.lower().encode()).hexdigest()+'.lock')
    with path.open('a+b') as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError('其他本地进程正在操作这个实例，请先检查任务状态。') from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def main():
    argv = sys.argv[1:]
    opts = parse(argv)
    guard = instance_lock(opts.instance) if opts.command in ('smoke','run') else nullcontext()
    with guard, sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome',headless=opts.headless,chromium_sandbox=True)
        ctx = open_context(browser,opts.remember)
        try:
            run(ctx.new_page(),argv)
        finally:
            ctx.close()
            browser.close()


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError,TimeoutError) as exc:
        sys.exit(str(exc))
    except BrowserError as exc:
        # Avoid printing browser error traces containing redirected login URLs.
        sys.exit('浏览器操作失败：'+type(exc).__name__+'，请检查登录、任务名、平台状态与界面。')


