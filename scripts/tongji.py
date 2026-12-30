"""同济 AGI Notebook Lab 实例和作业管理。默认仅查询状态。"""
import argparse
from contextlib import contextmanager, redirect_stdout
import json
import warnings
import getpass
import hashlib
import inspect
import os
import re
import signal
import sys
import time
import uuid
from pathlib import Path

from playwright.sync_api import sync_playwright, Error as BrowserError
from weights import export_weights, receive_weights

PORTAL = 'https://agi.tongji.edu.cn/model-training/notebook'
COURSE = '大模型 LoRA 微调（课程示例）'
TASK_API = 'https://agi.tongji.edu.cn/api/v1/training/notebook-tasks'
SKILL_DIR = Path(__file__).resolve().parents[1]
LOGIN_HINT = f'请在本机交互终端执行 python -B -u "{Path(__file__).resolve()}" login，输入同济账号和密码（密码隐藏）。'
BRIDGE = r'''// Runs inside this task's JupyterLab page. Browser session credentials stay there.
async ({base, op, route, method, body, kernel, code, id, stdoutOnly}) => {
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
      if (kind === 'stream' && (!stdoutOnly || c.name === 'stdout')) job.logs.push(c.text);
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
    import pywintypes
    try:
        state = json.loads(win32crypt.CryptUnprotectData(STATE.read_bytes(),None,None,None,1)[1])
    except (pywintypes.error, ValueError):
        return None
    if isinstance(state,dict) and all(isinstance(state.get(k),list) for k in ('cookies','origins')):
        return state
    return None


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
    def redirected():
        # Pump Playwright events queued while synchronous console input was blocked.
        page.wait_for_timeout(250)
        return (page.url.split('?')[0] != IAM_PAGE or
                not page.locator('form#authen1Form:visible').count())

    fields()
    user=input('同济工号/学号（若已在网页登录，请直接回车）：').strip()
    if redirected():
        return
    if not user:
        raise RuntimeError('登录已取消')
    with warnings.catch_warnings():
        warnings.simplefilter('error',getpass.GetPassWarning)
        secret=getpass.getpass('同济密码（隐藏输入，仅提交一次，若已在网页登录请直接回车）：')
    try:
        if redirected():
            return
        if not secret:
            raise RuntimeError('登录已取消')
        fields().locator('input[name="j_username"]:visible').fill(user)
        fields().locator('input[name="j_password"][type=password]:visible').fill(secret)
        button(fields(),'登录').click()
    finally:
        del secret


def wait_login(page, opts):
    """有本机保存的登录凭证就直接进入平台；凭证失效时在终端输入账号密码。"""
    try:
        return _wait_login(page, opts)
    except BrowserError as exc:
        if page.is_closed() or type(exc).__name__ == 'TargetClosedError':
            raise RuntimeError('登录窗口已关闭，未确认保存凭证。请重新登录，等待终端提示成功后再关闭窗口。') from None
        raise


def _wait_login(page, opts):
    if page.url.split('?')[0] != PORTAL:
        page.goto(PORTAL, wait_until='domcontentloaded', timeout=60000)
    end = time.monotonic()+(30 if opts.headless else opts.login_timeout)
    clicked = submitted = notified = False
    while time.monotonic() < end:
        url = page.url.split('?')[0]
        if url==PORTAL and button(page,'创建任务').is_visible():
            # 每次成功进入平台都刷新本机凭证，避免临近过期时反复要求重新登录。
            protect_state(page.context,page)
            return
        if url=='https://agi.tongji.edu.cn/login' and not clicked:
            sso=page.get_by_role('button',name=re.compile(r'^统一身份认证登录'))
            if sso.is_visible():
                clicked=True
                sso.click()
                continue
        if url==IAM_PAGE and not opts.browser_login and not submitted and page.locator('form#authen1Form:visible').count():
            if opts.headless or not sys.stdin.isatty():
                raise RuntimeError('登录凭证缺失或已失效。'+LOGIN_HINT)
            # 有界面模式下直接使用统一认证表单，密码隐藏输入，只提交一次。
            submitted=True
            password_login(page)
            end=time.monotonic()+opts.login_timeout
            continue
        if submitted and not notified and url.startswith(IAM+'/'):
            log('如需验证码或二次验证，请在统一认证窗口完成。')
            notified=True
        if url.startswith('https://agi.tongji.edu.cn/') and url!=PORTAL and (
                page.get_by_role('button',name='账号与个人信息').is_visible()):
            page.goto(PORTAL,wait_until='domcontentloaded')
        page.wait_for_timeout(600)
    raise TimeoutError('未完成认证，请使用有界面模式检查登录、验证码或二次验证。')


def record_path(workspace, instance, group='instances'):
    root = workspace.resolve(strict=True)
    if not root.is_dir():
        raise ValueError('请指定项目工作区目录')
    folder = root / '.tongji-gpu' / group
    path = folder / (instance + '.json')
    resolved = path.resolve()
    if (not resolved.is_relative_to(root) or resolved.is_relative_to(SKILL_DIR)
            or root.is_relative_to(SKILL_DIR) or path.is_symlink()):
        raise ValueError('实例记录必须位于项目内，且不得写入技能目录。请指定 --workspace <项目目录>')
    folder.mkdir(parents=True, exist_ok=True)
    return path


def record_instance(opts, deleted=False):
    path = record_path(opts.workspace, opts.instance)
    record = dict(task=opts.task, instance=opts.instance, deleted=deleted)
    tmp = path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    tmp.replace(path)
    log('实例记录', path)


def task_list(page):
    """Read the portal's own paginated response without exporting session credentials."""
    def read(action):
        with page.expect_response(lambda r: r.url.split('?')[0] == TASK_API and
                                  r.request.method == 'GET') as reply:
            action()
        data = reply.value.json()['data']
        return data

    data = read(lambda: button(page, '刷新').click())
    while True:
        yield from data['list']
        if data['page'] * data['page_size'] >= data['total']:
            return
        previous = data['page']
        data = read(lambda: page.locator('.el-pagination .btn-next').click())
        if data['page'] != previous + 1:
            raise RuntimeError('任务列表分页发生变化，请重新核对实例')


def resolve_instance(page, opts):
    row = next((x for x in task_list(page) if x['container_name'] == opts.instance), None)
    if not row or (opts.task and row['task_name'] != opts.task):
        raise RuntimeError('未找到匹配的任务和实例 ID')
    opts.task = row['task_name']
    return task_row(page, opts)


def create_instance(page, opts):
    # Same names are legal on AGI. Only follow the task_id returned by this POST.
    button(page, '创建任务').click()
    page.wait_for_url('https://agi.tongji.edu.cn/model-training/create-notebook')
    page.get_by_placeholder('请输入任务名称').fill(opts.task)
    page.locator('.plan-card.is-checked').get_by_text('免费包', exact=True).wait_for()
    page.locator('.el-select:visible').click()
    page.get_by_role('option', name=COURSE, exact=True).click()
    page.get_by_text(re.compile(r'^K100_AI\s*x\s*1$')).first.wait_for()
    log('提交新任务', opts.task, COURSE)
    with page.expect_response(lambda r: r.url.split('?')[0] == TASK_API and
                              r.request.method == 'POST', timeout=30000) as reply:
        button(page, '创建任务').click()
    response = reply.value
    if not response.ok:
        raise RuntimeError('创建请求未成功，请先核对工作台，勿重复提交')
    payload = response.json()
    result = payload.get('data')
    if str(payload.get('code')) != '200' or not isinstance(result, dict) or not result.get('task_id'):
        raise RuntimeError('创建结果待核实，请先检查工作台，勿重复提交')
    for _ in range(10):
        page.goto(PORTAL, wait_until='domcontentloaded')
        item = next((x for x in task_list(page) if x['task_id'] == result['task_id']), None)
        if item and item.get('container_name'):
            instance = item['container_name']
            if (item['task_name'] != opts.task or item['course_name'] != COURSE
                    or not re.fullmatch('notebook-[a-zA-Z0-9-]+', instance)):
                raise RuntimeError('不能唯一核对新实例，已停止后续操作，请检查工作台')
            opts.instance = instance
            log('新实例', opts.task, instance)
            return
        page.wait_for_timeout(1000)
    raise RuntimeError('尚未查到新实例，请检查工作台，勿重复创建')


def delete_test_instance(page, opts):
    row = task_row(page, opts)
    if not stopped(row):
        raise RuntimeError('实例未确认停止，不能删除')
    button(row, '删除').click()
    dialog = page.locator('[role=dialog]:visible, [role=alertdialog]:visible')
    dialog.get_by_text(opts.task, exact=False).first.wait_for()
    dialog.get_by_role('button', name=re.compile('^(确认删除|确定删除|删除|确认|确定)$')).click()
    dialog.wait_for(state='hidden')
    page.goto(PORTAL, wait_until='domcontentloaded')
    if any(x['container_name'] == opts.instance for x in task_list(page)):
        raise RuntimeError('未确认实例已删除')
    record_instance(opts, deleted=True)
    log('已确认删除实例' if opts.command == 'delete' else '已确认删除测试实例', opts.task, opts.instance)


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
    return wait_started(page, row, opts)


def wait_started(page, row, opts):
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
            row = resolve_instance(page,opts)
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
    log('Jupyter 内核',name)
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
{inspect.getsource(export_weights)}
if target.is_file():
    print('TONGJI_RESULT {tag}', *export_weights(target), flush=True)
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
        result = re.search(r'TONGJI_RESULT '+tag+r' (file|parts) ([0-9a-f]{64})',tail)
        if result:
            receive_weights(api,opts.out/(tag+'.pt'),*result.groups())
        elif opts.command == 'smoke' or opts.test:
            raise RuntimeError('未收到测试权重')
        else:
            log('训练完成，未收到 TONGJI_OUTPUT 文件，请在云端 output/ 查看结果。')
    finally:
        try:
            call('close',id=mid)
        finally:
            api('DELETE',route)
            log('测试内核已关闭。')

def emit(data):
    print(json.dumps(data, ensure_ascii=False, separators=(',', ':')), flush=True)


class BriefParser(argparse.ArgumentParser):
    validated_args = False

    def error(self, message):
        # argparse's own diagnostics may quote arbitrary argv values.
        emit(dict(ok=False, state='invalid', error=message if self.validated_args else '参数无效，请检查 --help'))
        raise SystemExit(2)


def parse(argv):
    import manager
    parser = BriefParser if '--brief' in argv else argparse.ArgumentParser
    p = parser(description=__doc__)
    p.add_argument('command', choices=['login','status','smoke','run','upload',*manager.COMMANDS],nargs='?',default='status')
    manager.arguments(p)
    p.add_argument('--script', type=Path, help='运行一个受信任的独立 Python 文件')
    data=p.add_mutually_exclusive_group()
    data.add_argument('--data',type=Path,help='上传单个数据文件到我的文件')
    data.add_argument('--remote-data',help='复用已上传的 my-files 文件名')
    p.add_argument('--digest',help='复用远程文件时可选的 SHA-256')
    p.add_argument('--upload-timeout',type=int,default=1800)
    p.add_argument('--task',help='用户决定的新任务名，指定旧实例时用于核对')
    p.add_argument('--instance',help='指定旧实例 ID，省略时 run/smoke 创建新实例')
    p.add_argument('--workspace',type=Path,default=Path.cwd(),help='项目目录，默认当前工作目录')
    p.add_argument('--test',action='store_true',help='测试用 run，结束后删除本次新建实例')
    p.add_argument('--out',type=Path)
    p.add_argument('--timeout',type=int,default=1200,help='内核执行时限，单位秒')
    p.add_argument('--start-timeout',type=int,default=120)
    p.add_argument('--login-timeout',type=int,default=300)
    p.add_argument('--remember',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--ask-login',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--headless',action='store_true',help='使用本机保存的登录凭证后台运行，凭证失效时直接报错')
    p.add_argument('--browser-login',action='store_true',help='仅用于 login，在浏览器中完成全部登录步骤')
    o=p.parse_args(argv)
    p.validated_args = True
    if o.browser_login and (o.command != 'login' or o.headless):
        p.error('--browser-login 仅适用于有界面模式的 login')
    manager.validate(p, o)
    if (o.command=='run' and not o.managed) != bool(o.script):
        p.error('run 需要 --script，其他命令不接受 --script')
    if o.command=='upload' and not o.managed and not o.data:
        p.error('upload 需要 --data')
    if (o.data or o.remote_data) and o.command not in ('run','upload'):
        p.error('仅 run 或 upload 可指定数据文件')
    if o.digest and not o.remote_data:
        p.error('--digest 需与 --remote-data 一起使用')
    if o.task is not None and (not o.task.strip() or o.task != o.task.strip()):
        p.error('请检查任务名')
    if o.instance is not None and not re.fullmatch('notebook-[a-zA-Z0-9-]+',o.instance):
        p.error('请检查实例 ID')
    if o.command == 'status' and not o.instance:
        p.error('查状态需要 --instance')
    if o.command in ('run','smoke') and not (o.instance or o.task):
        p.error('请提供用户决定的 --task 新任务名，或指定旧实例 --instance')
    if o.test and o.command != 'run':
        p.error('--test 只适用于 run，smoke 自动清理新实例')
    o.out = o.out or o.workspace/'artifacts'/'tongji-gpu'
    if min(o.timeout,o.start_timeout,o.login_timeout,o.upload_timeout) <= 0:
        p.error('时间上限必须为正')
    return o


def run(page, opts):
    if opts.managed:
        import manager
        return manager.dispatch(sys.modules[__name__], page, opts)
    source = None
    if opts.command in ('status','smoke','run'):
        record_path(opts.workspace, opts.instance or 'new')
    check_data(opts)
    if opts.command in ('run','smoke'):
        path = opts.script
        if path and path.stat().st_size>1024*1024:
            raise ValueError('仅支持 1 MiB 内的单个脚本')
        source = path.read_text(encoding='utf-8-sig') if path else EXAMPLE
        compile(source,str(path or 'smoke.py'),'exec')
    page.set_default_timeout(12000)
    wait_login(page, opts)
    if opts.command == 'login':
        log('已登录同济 AGI，已更新本机加密会话。')
        return
    if opts.data:
        upload_data(page,opts)
        if opts.command=='upload':
            return
        page.goto(PORTAL,wait_until='domcontentloaded')
    if opts.command == 'status':
        row = resolve_instance(page, opts)
        record_instance(opts)
        if opts.brief:
            opts.result['state'] = ('stopped' if stopped(row) else
                                    'running' if button(row, 'JupyterLab').is_visible() and
                                    '运行中' in row.inner_text() else 'unknown')
        else:
            log(opts.task,opts.instance,'已停止' if stopped(row) else '运行中或状态待确认')
        return
    created = not opts.instance
    if created:
        with instance_lock('create-'+opts.task):
            create_instance(page, opts)
    with instance_lock(opts.instance):
        row = None
        if not created:
            row = resolve_instance(page, opts)
            record_instance(opts)
            if not stopped(row):
                raise RuntimeError('拒绝接管未停止的实例')
        execute(page, row, opts, source, created)


def execute(page, row, opts, source, created):
    previous = None if created else started_at(row)
    stamp = None
    lab = None
    base = '/nb/'+opts.instance+'/'
    try:
        if created:
            record_instance(opts)
            row = task_row(page, opts)
        stamp = wait_started(page,row,opts) if created and not stopped(row) else start(page,row,opts)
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
        else:
            if created and (opts.command == 'smoke' or opts.test):
                try:
                    delete_test_instance(page, opts)
                except Exception:
                    log('测试实例已停机，删除待核对', opts.task, opts.instance, PORTAL)
                    raise
        finally:
            signal.signal(signal.SIGINT,old)
            if lab and not lab.is_closed():
                lab.close()


def open_context(browser, remember=True, *, headless=False):
    state=recall_state() if remember else None
    if not state and headless:
        raise RuntimeError('没有可用的本机凭证。'+LOGIN_HINT)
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
def instance_lock(instance, *, on_busy=None):
    """Prevent overlapping starts from multiple local project sessions."""
    import errno
    import msvcrt
    directory = STATE.parent / 'locks'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(instance.lower().encode()).hexdigest()+'.lock')
    with path.open('a+b') as handle:
        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):
                    raise
                if on_busy is None:
                    raise RuntimeError('其他本地进程正在操作这个实例，请先检查任务状态。') from exc
                on_busy()
                time.sleep(2)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def session(opts):
    import manager
    if opts.command == 'login' and not opts.headless:
        if opts.browser_login:
            log('请在浏览器中完成登录，凭证保存后窗口会自动关闭。')
        else:
            log('如需登录，请在终端输入学号和密码，浏览器仅用于二次验证。请等待窗口自动关闭。')
            log('若已在网页登录，请在终端直接回车。全程使用浏览器可运行 login --browser-login。')
    with manager.watch_status(sys.modules[__name__], opts), sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome',headless=opts.headless,chromium_sandbox=True)
        ctx = open_context(browser,headless=opts.headless)
        try:
            run(ctx.new_page(),opts)
        finally:
            ctx.close()
            browser.close()


def brief_error(exc):
    # Never return driver errors, arbitrary remote text, paths or command payloads.
    if isinstance(exc, BrowserError):
        return '浏览器操作失败，请检查登录和平台状态'
    if isinstance(exc, KeyboardInterrupt):
        return '操作被中断'
    message = str(exc)
    if message.endswith(LOGIN_HINT):
        return '登录凭证缺失或已失效，请在交互终端运行 login'
    if isinstance(exc, FileNotFoundError):
        return '找不到文件或记录，请核对路径、--workspace 和 --job'
    if isinstance(exc, FileExistsError):
        return '目标已存在，请更换路径'
    if isinstance(exc, TimeoutError):
        return '操作超时，请核对平台状态'
    if isinstance(exc, ConnectionError):
        return '远端连接中断'
    if re.fullmatch(r'(?:RuntimeError: )?(?:pip|venv|torch GPU 运算检查) (?:超时|失败，退出码 -?[0-9]+)', message):
        return message
    for reason in ('拒绝自动接管未停止的实例', '实例已停止或启动时间已改变', '该作业没有当前实例的停机权限',
                   '未找到匹配的任务和实例 ID', '其他本地进程正在操作这个实例', '作业记录与目标不匹配',
                   '无法核对启动时间', '无法核对实例启动时间', '无法确认自动停机', '该实例有自动停机作业',
                   '作业状态无法确认', '作业未成功完成', '远端作业 ID 不匹配', '实例启动时间已改变',
                   '平台要求额外确认', '实例未确认停止，不能删除', '未确认实例已删除', '需要运行中的实例，请先 start',
                   '请指定项目工作区目录', '实例记录必须位于项目内，且不得写入技能目录',
                   '--project 必须指向可上传的项目目录', '项目中未找到依赖文件',
                   '创建请求未成功', '创建结果待核实', '不能唯一核对新实例', '尚未查到新实例'):
        if message.startswith(reason):
            return reason
    return type(exc).__name__ + '，请核对参数、权限和远端状态'


def brief_result(o, error):
    import manager
    states = dict(create='running', start='running', stop='stopped', delete='deleted',
                  login='authenticated')
    result = dict(ok=error is None, command=o.command,
                  state='unknown' if error else states.get(o.command, 'succeeded'))
    if o.command in manager.JOB_COMMANDS:
        result.update(job=o.job, instance=o.instance, cwd=o.cwd, exit_code=None)
    if o.command in (*manager.JOB_COMMANDS, 'stop'):
        result.update(stop_confirmed=getattr(o, 'stop_confirmed', False))
    for key in (('job',) if o.command in manager.READ else ('instance', 'task', 'job', 'cwd')):
        if getattr(o, key):
            result[key] = getattr(o, key)
    result.update(o.result)
    if error:
        result['error'] = brief_error(error)
        if getattr(o, 'needs_check', False) and not result.get('stop_confirmed'):
            if o.command == 'watch' or getattr(o, 'launch_attempted', False):
                result.setdefault('hint', '未确认停机，请立即核对平台状态，重连 watch --job ' + o.job)
            else:
                result.setdefault('hint', '请立即核对平台实例状态，勿重复提交')
        elif o.command == 'exec' and getattr(o, 'launch_attempted', False):
            result.setdefault('hint', 'exec 不自动停机，请核对实例状态')
    elif o.detach:
        result['hint'] = '请保持本机联网'
    if getattr(o, 'logs_unavailable', False):
        result.setdefault('hint', '未读取到日志，请稍后使用 logs --job ' + o.job)
    return result


def main():
    opts = parse(sys.argv[1:])
    if not opts.brief:
        return session(opts)
    try:
        with open(os.devnull, 'w', encoding='utf-8') as sink, redirect_stdout(sink):
            session(opts)
    except (Exception, KeyboardInterrupt) as exc:
        emit(brief_result(opts, exc))
        raise SystemExit(1) from None
    emit(brief_result(opts, None))


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError,TimeoutError,ValueError,OSError) as exc:
        sys.exit(str(exc))
    except BrowserError as exc:
        # Avoid printing browser error traces containing redirected login URLs.
        sys.exit('浏览器操作失败：'+type(exc).__name__+'，请检查登录、任务名、平台状态与界面。')


