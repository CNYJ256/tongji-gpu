"""Instance lifecycle, temporary Jupyter kernels and local job ownership."""
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


COMMANDS = ['create', 'start', 'stop', 'delete', 'download', 'setup', 'exec',
            'resume', 'logs', 'monitor', 'watch']
READ = ('logs', 'monitor')
AUTO = ('run', 'resume')
JOB_COMMANDS = (*AUTO, 'exec', 'watch')


def arguments(p):
    p.add_argument('--brief', action='store_true', help='配合 --headless 输出单行 JSON，默认保留末尾 20 行日志')
    p.add_argument('--cmd', help='在远端运行的命令')
    p.add_argument('--project', type=Path, help='上传到新作业目录的本地项目')
    p.add_argument('--cwd', help='相对远端主目录的工作目录')
    p.add_argument('--requirements', help='工作目录下的依赖文件')
    p.add_argument('--env', action='append', default=[], help='KEY=VALUE，可重复')
    p.add_argument('--job', help='本项目的作业 ID')
    p.add_argument('--detach', action='store_true', help='本机后台监控，完成后自动停机')
    p.add_argument('--local', type=Path, help='本地完整路径')
    p.add_argument('--remote', help='相对远端主目录的完整路径')
    p.add_argument('--lines', type=int, help='日志末尾行数')


def validate(p, o):
    c = o.command
    o.managed = c in COMMANDS or (c == 'run' and o.cmd is not None) or (
        c == 'upload' and not o.data)
    o.result = {}
    if o.brief and not o.managed and c not in ('login', 'status'):
        p.error('--brief 不支持 run --script、smoke 或 upload --data')
    if o.brief and not o.headless:
        p.error('--brief 需要 --headless，首次登录请单独运行 login')
    if not o.managed:
        if any(v is not None for v in (o.local, o.remote, o.project, o.cmd, o.cwd,
                                        o.requirements, o.job, o.lines)) or o.env or o.detach:
            p.error('该命令不接受作业参数')
        return
    if o.test or o.script or o.data or o.remote_data or o.digest:
        p.error('不支持混用旧版脚本、数据或测试参数')
    if c == 'create' and (o.instance or not o.task):
        p.error('create 需要新任务名 --task，不接受 --instance')
    if c in (*READ, 'watch', 'resume'):
        if not re.fullmatch('[a-f0-9]{32}', o.job or ''):
            p.error('请指定有效的 --job 作业 ID')
    elif o.job is not None:
        p.error('该命令不接受 --job')
    elif c not in ('create', 'run') and not o.instance:
        p.error('请显式指定 --instance')
    if c == 'delete' and not o.task:
        p.error('删除还需指定 --task 核对任务名')
    if c in ('download', 'upload'):
        if not o.local or not o.remote:
            p.error('需要 --local 和 --remote 完整路径')
    elif o.local or o.remote is not None:
        p.error('仅上传下载接受 --local 和 --remote')
    if c in (*AUTO, 'exec'):
        if not o.cmd or not o.cmd.strip():
            p.error('请提供 --cmd')
    elif o.cmd is not None or o.env:
        p.error('仅 run、exec、resume 接受 --cmd 和 --env')
    if (o.cwd is not None and c not in ('run', 'setup', 'exec')) or (
            o.project and c != 'run') or (o.detach and c not in AUTO) or (
            o.requirements is not None and c not in (*AUTO, 'setup')):
        p.error('请检查 --cwd、--project、--detach、--requirements 的适用命令')
    if o.lines is not None and (o.lines <= 0 or not (
            c == 'logs' or (o.brief and c in JOB_COMMANDS and not o.detach))):
        p.error('--lines 仅用于 logs 或 --brief 前台作业，且必须为正数')
    for path in (o.cwd, o.remote, o.requirements):
        if path is not None and not relative(path):
            p.error('远端路径必须是相对路径，不能包含 ..')
    if o.cwd and (not workdir(o.cwd) or (o.project and o.cwd == 'code')):
        p.error('--cwd 应位于 code 下，上传项目时需指定子目录')
    if o.remote and (not portable(o.remote) or '/' not in o.remote or
                     o.remote.split('/')[0] not in ('code', 'output', 'my-files')):
        p.error('请指定 code、output 或 my-files 下的完整路径')
    if o.requirements and not portable(o.requirements):
        p.error('依赖文件路径无效')
    if c == 'run' and o.requirements and not (o.cwd or o.project):
        p.error('使用 --requirements 时请提供 --project 或已有 --cwd')
    o.variables = {}
    for pair in o.env:
        key, sep, value = pair.partition('=')
        if not sep or not re.fullmatch('[a-zA-Z_][a-zA-Z_0-9]*', key):
            p.error('--env 需使用 KEY=VALUE')
        o.variables[key] = value


def relative(path):
    return (isinstance(path, str) and path.strip() and not path.startswith(('/', '~'))
            and '..' not in path.split('/') and not re.search(r'[\\:\x00-\x1f]', path))


def portable(path):
    import transfer
    try:
        for name in path.split('/'):
            transfer._check(name)
    except ValueError:
        return False
    return True


def workdir(path):
    return relative(path) and path.split('/')[0] == 'code' and portable(path)


@contextmanager
def bridge(tj, page, row, o):
    base = '/nb/' + o.instance + '/'
    lab = tj.open_lab(page, row, base)
    kernel = None

    def call(op, **params):
        return lab.evaluate(tj.BRIDGE, dict(op=op, base=base, **params))

    def api(method, route, body=None):
        return call('rest', method=method, route=route, body=body)

    def execute(code):
        nonlocal kernel
        if kernel is None:
            name = api('GET', 'kernelspecs')['default']
            kernel = api('POST', 'kernels', dict(name=name))['id']
        mid = uuid.uuid4().hex
        call('start', id=mid, kernel=kernel, code=code, stdoutOnly=True)
        try:
            chunks = []
            end = time.monotonic() + max(60, o.timeout)
            while time.monotonic() < end:
                result = call('poll', id=mid)
                chunks.extend(result['logs'])
                if result['error']:
                    if result['error'].startswith('WebSocket '):
                        raise ConnectionError(result['error'])
                    raise RuntimeError(result['error'][:500])
                if result['done']:
                    return ''.join(chunks)
                lab.wait_for_timeout(150)
            raise TimeoutError('远程内核操作超时')
        finally:
            call('close', id=mid)

    try:
        yield api, execute
    finally:
        try:
            if kernel:
                api('DELETE', 'kernels/' + kernel)
        finally:
            if not lab.is_closed():
                lab.close()


def save(path, record):
    tmp = path.with_suffix('.' + uuid.uuid4().hex + '.tmp')
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    tmp.replace(path)


def load_job(tj, o):
    path = tj.record_path(o.workspace, o.job, 'jobs')
    job = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(job, dict) or job.get('job_id') != o.job
            or not isinstance(job.get('instance'), str)
            or not re.fullmatch('notebook-[a-zA-Z0-9-]+', job['instance'])
            or not isinstance(job.get('task'), str) or not job['task'].strip()
            or not workdir(job.get('cwd')) or not job.get('stamp')
            or (o.instance and o.instance != job['instance'])
            or (o.task and o.task != job['task'])):
        raise ValueError('作业记录与目标不匹配')
    o.instance, o.task, o.cwd = job['instance'], job['task'], job['cwd']
    return job


def owner_path(tj, instance):
    key = hashlib.sha256(instance.lower().encode()).hexdigest()
    return tj.STATE.parent / 'locks' / (key + '.json')


def check_owner(tj, job):
    path = owner_path(tj, job['instance'])
    if not job.get('auto_stop') or not path.exists() or json.loads(
            path.read_text(encoding='utf-8')) != job:
        raise RuntimeError('该作业没有当前实例的停机权限，拒绝自动停机')


@contextmanager
def watch_status(tj, o):
    if o.command != 'watch':
        yield
        return
    with tj.instance_lock('watch-' + o.job):
        check_owner(tj, load_job(tj, o))
        o.needs_check = True
        with report_status(tj, o):
            yield


@contextmanager
def report_status(tj, o):
    path = tj.record_path(o.workspace, o.job, 'watch')

    def update(state, error=None):
        try:
            save(path, dict(pid=os.getpid(), state=state, updated_at=time.time(),
                            stage=getattr(o, 'stage', 'browser'), error=error,
                            job_state=getattr(o, 'job_state', None),
                            stop_confirmed=getattr(o, 'stop_confirmed', False)))
        except OSError:
            tj.log('无法更新监控状态文件', path)

    o.report = update
    update('started')
    try:
        yield
    except BaseException as exc:
        update('failed', type(exc).__name__)
        raise
    else:
        update('completed')


def spawn_watch(tj, o):
    path = tj.record_path(o.workspace, o.job, 'watch')
    args = [sys.executable, '-B', '-u', str(Path(tj.__file__).resolve()), 'watch',
            '--workspace', str(o.workspace.resolve()), '--job', o.job, '--headless']
    child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                             env=dict(os.environ, TONGJI_WATCH_JOB=o.job))
    o.result.update(watcher_pid=child.pid)
    tj.log('后台监控 PID', child.pid, '状态', path, '请保持本机联网。断线后可重连 watch --job', o.job)


def tail(tj, execute, o):
    import jobs
    if o.brief:
        data = jobs.logs(execute, o.job, lines=o.lines or 20, limit=4096)
        o.result.update(logs=data['logs'], truncated=data['truncated'])
    else:
        tj.log(jobs.logs(execute, o.job, lines=o.lines or 100))


def observe(tj, execute, o):
    import jobs
    while True:
        info = jobs.inspect_job(execute, o.job, monitor=o.command == 'monitor')
        if info.get('job_id') != o.job:
            raise RuntimeError('远端作业 ID 不匹配')
        o.job_state = info['state'] if info['state'] in (
            'running', 'succeeded', 'failed', 'timeout', 'lost') else 'unknown'
        if o.brief:
            code = info.get('exit_code')
            o.result.update(state=o.job_state, exit_code=code if isinstance(code, int) else None)
        if o.command == 'monitor':
            if o.brief:
                o.result['monitor'] = info.get('monitor', '')[-1024:]
            else:
                tj.log(json.dumps(info, ensure_ascii=False))
            return
        if hasattr(o, 'report'):
            o.report('running')
        if info['state'] != 'running':
            tj.log('作业', o.job, info['state'], 'exit_code', info.get('exit_code'))
            if info['state'] not in ('succeeded', 'failed', 'timeout'):
                raise RuntimeError('作业状态无法确认，请检查远端进程和实例')
            if o.command == 'watch' and os.getenv('TONGJI_WATCH_JOB') == o.job:
                return info
            try:
                tail(tj, execute, o)
            except Exception:
                o.logs_unavailable = True
                tj.log('未读取到日志，请稍后使用 logs --job', o.job)
            return info
        time.sleep(5)


def ensure_success(info):
    if info['state'] != 'succeeded':
        raise RuntimeError('作业未成功完成，状态为 ' + info['state'])


def finish(tj, page, o, job):
    # Always under the instance lock, even for a reconnected watcher.
    if (o.instance, o.task, o.job) != (job['instance'], job['task'], job['job_id']):
        raise RuntimeError('作业与目标不匹配')
    check_owner(tj, job)
    tj.release(page, o, job['stamp'], None)
    o.stop_confirmed = True
    owner_path(tj, o.instance).unlink()


def watch(tj, page, o, job):
    for attempt in range(4):
        o.stage = 'owner'
        check_owner(tj, job)
        try:
            o.stage = 'login'
            if attempt:
                page.goto(tj.PORTAL, wait_until='domcontentloaded')
            tj.wait_login(page, o)
            o.stage = 'instance'
            row = tj.resolve_instance(page, o)
            if tj.stopped(row) or tj.started_at(row) != job['stamp']:
                raise RuntimeError('实例已停止或启动时间已改变，请检查实例')
            o.stage = 'inspect'
            with bridge(tj, page, row, o) as (_, execute):
                info = observe(tj, execute, o)
            break
        except (tj.BrowserError, TimeoutError, ConnectionError, json.JSONDecodeError):
            if attempt == 3:
                raise
            if hasattr(o, 'report'):
                o.report('reconnecting')
            tj.log('监控断线，正在重连', attempt + 1)
            time.sleep(2 ** attempt)
    def waiting():
        check_owner(tj, job)
        if hasattr(o, 'report'):
            o.report('waiting')

    o.stage = 'lock'
    with tj.instance_lock(o.instance, on_busy=waiting):
        o.stage = 'stop'
        finish(tj, page, o, job)
    o.stage = info['state']
    ensure_success(info)


def submit(tj, page, row, o, stamp):
    import jobs
    import transfer
    auto = o.command in AUTO
    owner = owner_path(tj, o.instance)
    o.job = uuid.uuid4().hex
    o.cwd = o.cwd or ('code/' + o.job if auto else 'code')
    job = dict(job_id=o.job, instance=o.instance, task=o.task, cwd=o.cwd,
               stamp=stamp, auto_stop=auto, created_at=time.time())
    registered = False
    try:
        path = tj.record_path(o.workspace, o.job, 'jobs')
        with bridge(tj, page, row, o) as (api, execute):
            if o.project:
                tj.log('上传 SHA-256', transfer.upload(api, execute, o.project, o.cwd))
            if o.requirements:
                tj.log(jobs.setup(execute, o.cwd, o.requirements))
            save(path, job)
            if auto:
                save(owner, job)
                registered = True
            tj.log('作业', o.job, '实例', o.instance, '目录', o.cwd)
            o.launch_attempted = True
            jobs.launch(execute, o.job, o.cmd, o.cwd, o.variables, o.timeout)
            o.result.update(state='submitted')
            if not o.detach:
                info = observe(tj, execute, o)
    except BaseException:
        if registered:
            tj.log('未确认自动停机，请检查实例，重连 watch --job', o.job)
        elif auto and stamp:
            # No launch attempt yet. release checks the same boot again before stopping.
            tj.release(page, o, stamp, None)
            o.stop_confirmed = True
        raise
    if o.detach:
        try:
            spawn_watch(tj, o)
        except Exception:
            o.result['hint'] = '后台监控未启动，未确认停机，请执行 watch --job ' + o.job
            tj.log('后台监控未启动，请执行 watch --job', o.job)
            raise
        return
    if auto:
        finish(tj, page, o, job)
    ensure_success(info)


def operate(tj, page, o, created):
    import jobs
    import transfer
    row = tj.task_row(page, o) if created else tj.resolve_instance(page, o)
    tj.record_instance(o)
    c = o.command
    owner = owner_path(tj, o.instance)
    if c == 'delete':
        tj.delete_test_instance(page, o)
        owner.unlink(missing_ok=True)
        return
    if c == 'stop':
        if tj.stopped(row):
            o.stop_confirmed = True
            owner.unlink(missing_ok=True)
            return tj.log('实例已停止', o.instance)
        o.needs_check = True
        stamp = tj.started_at(row)
        if not stamp:
            raise RuntimeError('无法核对实例启动时间，拒绝停止')
        tj.release(page, o, stamp, None)
        o.stop_confirmed = True
        owner.unlink(missing_ok=True)
        return
    if c in (*AUTO, 'create', 'start'):
        if tj.stopped(row):
            owner.unlink(missing_ok=True)
            o.needs_check = True
            stamp = tj.start(page, row, o)
        elif created or c == 'start':
            stamp = tj.wait_started(page, row, o)
        else:
            raise RuntimeError('拒绝自动接管未停止的实例；在运行中实例上请使用 exec')
        tj.log('实例运行中', o.instance, stamp)
        if c in ('create', 'start'):
            return
    else:
        if tj.stopped(row) or not tj.button(row, 'JupyterLab').is_visible():
            raise RuntimeError('需要运行中的实例，请先 start --instance ' + o.instance)
        stamp = tj.started_at(row)
        if c in ('setup', 'upload', 'exec') and owner.exists():
            raise RuntimeError('该实例有自动停机作业，请先检查其状态')
    if c in (*AUTO, 'exec'):
        if not stamp:
            raise RuntimeError('无法核对启动时间，请检查实例 ' + o.instance)
        return submit(tj, page, row, o, stamp)
    with bridge(tj, page, row, o) as (api, execute):
        if c in ('upload', 'download'):
            o.result['sha256'] = (transfer.upload(api, execute, o.local, o.remote) if c == 'upload'
                                  else transfer.download(api, execute, o.remote, o.local))
            tj.log('上传 SHA-256' if c == 'upload' else '下载 SHA-256', o.result['sha256'])
        elif c == 'setup':
            o.result['environment'] = jobs.setup(execute, o.cwd or 'code', o.requirements)
            tj.log(o.result['environment'])
        elif c == 'logs':
            tail(tj, execute, o)
        elif c == 'monitor':
            observe(tj, execute, o)


def dispatch(tj, page, o):
    tj.record_path(o.workspace, o.instance or 'new')
    if o.project:
        import transfer
        transfer._guard(o.project, source=True)
        if not o.project.is_dir() or transfer._skip(o.project):
            raise ValueError('--project 必须指向可上传的项目目录')
        if o.requirements and not (o.project / o.requirements).is_file():
            raise ValueError('项目中未找到依赖文件')
    if o.command in AUTO:
        tj.record_path(o.workspace, 'new', 'jobs')
    job = load_job(tj, o) if o.job else None
    page.set_default_timeout(12000)
    if o.command == 'watch':
        return watch(tj, page, o, job)
    tj.wait_login(page, o)
    created = not o.instance
    try:
        if created:
            with tj.instance_lock('create-' + o.task):
                o.needs_check = True
                tj.create_instance(page, o)
        with nullcontext() if o.command in READ else tj.instance_lock(o.instance):
            operate(tj, page, o, created)
    except BaseException:
        if o.command in (*AUTO, 'create', 'start') and not getattr(o, 'stop_confirmed', False):
            tj.log('警告：操作异常，请立即核对实例状态', o.instance or o.task, tj.PORTAL)
        raise
