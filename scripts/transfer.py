"""Verified project transfers over Jupyter Contents. Kernel helpers use Python 3.10."""
import base64
import hashlib
import inspect
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import tarfile
import tempfile
import uuid
import warnings


def _check(name):
    if (not name or name in ('.', '..') or name.endswith((' ', '.'))
            or any(c in '/\\:*?"<>|' or ord(c) < 32 for c in name)
            or PureWindowsPath(name).is_reserved()):
        raise ValueError('危险或不可移植的路径名 ' + repr(name))


def _protected(path):
    name = path.name.casefold()
    return name in {
        '.git', '.hg', '.svn', '.ssh', '.aws', '.azure', '.gnupg', '.kube',
        '.netrc', '.npmrc', '.pypirc', '.docker', '.config', '.local',
        '.tongji-gpu', '.tongji-jobs', 'tongjinotebookagent', '.venv', 'venv',
        '.tongji-venv',
        '.git-credentials', '.gitconfig', '.huggingface', '.kaggle', '.wandb',
        '.password', '.token', '.secrets', 'secrets', 'passwords', 'kaggle.json',
        'cookies', 'secret', 'tokens', '.auth', '.credentials',
        '.virtualenvs', 'virtualenv', 'pyvenv.cfg', 'conda-meta',
        '.cache', '.tox', '.nox', '.conda', '.ipynb_checkpoints',
        'id_rsa', 'id_ed25519', 'id_dsa', 'id_ecdsa', 'password', 'token',
    } or name.startswith(('.env', 'agi-session', 'credentials', 'secret.',
                          'secrets.', 'cookies.', 'token.', 'auth.json',
                          'password.', 'passwords.', 'tokens.', '.secret.',
                          'service-account', 'service_account', 'client_secret',
                          'storage_state', 'storage-state', '.tj-', 'tj-transfer-')
                         ) or (name.startswith('notebook-') and name.endswith('.json'))


def _link(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 1024


def _environment(path):
    return (path / 'pyvenv.cfg').exists() or (path / 'conda-meta').is_dir()


def _skip(path):
    name = path.name.casefold()
    if _protected(path) or name in {
        'locks', '__pycache__', 'node_modules',
        '.pytest_cache', '.mypy_cache', '.ruff_cache',
        '.idea', '.vscode', '.ds_store', 'thumbs.db', 'desktop.ini',
    } or name.endswith(('.pem', '.key', '.pfx', '.p12', '.pyc', '.pyo', '.egg-info')):
        return True
    info = path.lstat()
    if _link(info):
        return True
    if stat.S_ISDIR(info.st_mode):
        return _environment(path)
    return not stat.S_ISREG(info.st_mode)


def _guard(path, source=False, root=None):
    path = path.absolute()
    entries = []
    while path != root and path.name:
        entries.append(path)
        path = path.parent
    for entry in reversed(entries):
        # Local CLI paths may use "..". Check each traversed link before
        # normalizing. Remote paths have already passed _path.
        if entry.name == '..':
            continue
        _check(entry.name)
        try:
            info = entry.lstat()
        except FileNotFoundError:
            continue
        if _link(info) or (source and (_protected(entry) or
                                      (stat.S_ISDIR(info.st_mode) and _environment(entry)))):
            raise ValueError('拒绝传输受保护路径或链接')


def _path(remote):
    root, *parts = remote.split('/')
    if root not in ('code', 'output', 'my-files') or not parts:
        raise ValueError('请指定 code、output 或 my-files 下的完整路径')
    path = Path.home() / root
    for name in parts:
        _check(name)
        path /= name
        if path.is_symlink():
            raise ValueError('拒绝远程链接路径')
    return path


def _available(path):
    if os.path.lexists(path):
        raise FileExistsError(str(path))


def _pack(source, send, root=None):
    _guard(source, source=True, root=root)
    source = Path(os.path.abspath(source))
    if _skip(source):
        raise ValueError('拒绝传输受保护路径、链接或特殊文件')
    size = 4 * 1024**2
    total = hashlib.sha256()
    parts = []
    pending = bytearray()

    def flush():
        if pending:
            send(len(parts), pending)
            parts.append(hashlib.sha256(pending).hexdigest())
            total.update(pending)
            pending.clear()

    class Writer:
        def write(self, data):
            view = memoryview(data)
            while view:
                n = min(len(view), size - len(pending))
                pending.extend(view[:n])
                view = view[n:]
                if len(pending) == size:
                    flush()
            return len(data)

    def visit(folder):
        for child in sorted(folder.iterdir(), key=lambda p: p.name):
            if _skip(child):
                continue
            _check(child.name)
            info = tarfile.TarInfo(child.relative_to(source).as_posix())
            if child.is_dir():
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
                visit(child)
            else:
                with child.open('rb') as src:
                    info.size = os.fstat(src.fileno()).st_size
                    info.mode = 0o755 if child.stat().st_mode & 0o111 else 0o644
                    archive.addfile(info, src)

    directory = source.is_dir()
    if directory:
        with tarfile.open(fileobj=Writer(), mode='w|', bufsize=256 * 1024) as archive:
            visit(source)
    else:
        with source.open('rb') as src:
            shutil.copyfileobj(src, Writer(), size)
    flush()
    return directory, total.hexdigest(), parts


def _copy_exclusive(src, dst):
    # Non-atomic mount fallback. Never remove a partial tree: another writer
    # may already have populated it. The caller only cleans its private staging.
    if src.is_dir():
        dst.mkdir(mode=0o700)
        for child in src.iterdir():
            _copy_exclusive(child, dst / child.name)
        return
    expected = hashlib.sha256()
    actual = hashlib.sha256()
    mode = stat.S_IMODE(src.stat().st_mode) & 0o755
    with src.open('rb') as source, open(dst, 'xb', opener=lambda p, f: os.open(p, f, mode)) as out:
        for block in iter(lambda: source.read(1024**2), b''):
            expected.update(block)
            out.write(block)
    with dst.open('rb') as saved:
        for block in iter(lambda: saved.read(1024**2), b''):
            actual.update(block)
    if expected.digest() != actual.digest():
        raise IOError('发布后文件校验失败')


def _publish_linux(src, dst):
    import ctypes
    import errno
    libc = ctypes.CDLL(None, use_errno=True)
    # Some platform mounts reject renameat2(RENAME_NOREPLACE).
    if libc.renameat2(-100, os.fsencode(src), -100, os.fsencode(dst), 1):
        err = ctypes.get_errno()
        if err not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise OSError(err, os.strerror(err), str(dst))
        _copy_exclusive(src, dst)


def _publish(src, dst):
    if os.name == 'nt':
        src.rename(dst)  # Windows rename never replaces an existing destination.
    else:
        _publish_linux(src, dst)


def _validate(manifest):
    if not isinstance(manifest, (tuple, list)) or len(manifest) != 3:
        raise ValueError('无效传输清单')
    directory, digest, parts = manifest
    if type(directory) is not bool or not isinstance(parts, list):
        raise ValueError('无效传输清单')
    for value in (digest, *parts):
        if not isinstance(value, str) or len(value) != 64 or any(
                c not in '0123456789abcdef' for c in value):
            raise ValueError('无效 SHA-256')
    if not parts and (directory or digest != hashlib.sha256().hexdigest()):
        raise ValueError('缺少传输分片')
    return digest


def _receive(target, manifest, fetch, root=None):
    _validate(manifest)
    _guard(target, root=root)
    directory, digest, parts = manifest
    _available(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    total = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='.tj-') as tmp:
        payload = Path(tmp) / 'payload'
        with payload.open('xb') as dst:
            for i, expected in enumerate(parts):
                block = fetch(i, expected)
                if not 0 < len(block) <= 4 * 1024**2:
                    raise IOError('分片长度异常')
                if hashlib.sha256(block).hexdigest() != expected:
                    raise IOError(f'分片 {i} SHA-256 不一致')
                total.update(block)
                dst.write(block)
        if total.hexdigest() != digest:
            raise IOError('整体 SHA-256 不一致')
        if directory:
            tree = Path(tmp) / 'tree'
            tree.mkdir()
            with tarfile.open(payload, 'r:') as archive:
                for item in archive:
                    names = item.name.split('/')
                    for name in names:
                        _check(name)
                        if _protected(Path(name)):
                            raise ValueError('拒绝归档中的受保护路径')
                    out = tree.joinpath(*names)
                    if item.size < 0 or item.sparse is not None or item.linkname:
                        raise ValueError('无效归档项')
                    if item.type == tarfile.DIRTYPE and not item.size:
                        out.mkdir()
                    elif item.type in (tarfile.REGTYPE, tarfile.AREGTYPE):
                        with archive.extractfile(item) as src, out.open('xb') as dst:
                            shutil.copyfileobj(src, dst)
                        if os.name != 'nt':
                            out.chmod(0o755 if item.mode & 0o111 else 0o644)
                    else:
                        raise ValueError('拒绝归档链接或特殊文件')
            payload = tree
        _publish(payload, target)
    return digest


def _kernel(action, remote, tag, manifest):
    folder = Path.home() / 'my-files' / tag
    if action == 'cleanup':
        shutil.rmtree(folder)
        return
    path = _path(remote)
    root = Path.home() / remote.split('/')[0]  # Trusted platform mount.
    if action == 'prepare':
        _available(path)
        folder.mkdir(mode=0o700)
    elif action == 'install':
        print(_receive(path, manifest, lambda i, _: (folder / str(i)).read_bytes(), root))
    else:
        folder.mkdir(mode=0o700)

        def save(i, data):
            with (folder / str(i)).open('xb') as f:
                f.write(data)

        print(json.dumps(_pack(path, save, root)))


def _session(execute, remote):
    tag = 'tj-transfer-' + uuid.uuid4().hex
    source = 'import hashlib, json, os, shutil, stat, tarfile, tempfile\nfrom pathlib import Path, PureWindowsPath\n'
    source += '\n'.join(inspect.getsource(f) for f in
                        (_check, _protected, _link, _environment, _skip, _guard, _path,
                         _available, _pack, _copy_exclusive, _publish_linux,
                         _publish, _validate, _receive, _kernel))

    def run(action, manifest=None):
        return execute(source + f'\n_kernel({action!r}, {remote!r}, {tag!r}, {manifest!r})').strip()

    return run, 'contents/my-files/' + tag + '/'


def _cleanup(run):
    try:
        run('cleanup')
    except Exception as exc:
        warnings.warn(f'远程临时分片清理失败 {exc}')


def upload(api, execute, local: Path, remote: str):
    run, prefix = _session(execute, remote)

    def send(i, block):
        api('PUT', prefix + str(i), dict(type='file', format='base64',
                                         content=base64.b64encode(block).decode('ascii')))

    run('prepare')
    try:
        manifest = _pack(local, send)
        if run('install', manifest) != manifest[1]:
            raise IOError('远程校验结果异常')
        return manifest[1]
    finally:
        _cleanup(run)


def download(api, execute, remote: str, local: Path):
    _guard(local)
    _available(local)
    run, prefix = _session(execute, remote)
    try:
        manifest = json.loads(run('export'))
        digest = _validate(manifest)
        cache = local.parent / ('.tj-' + digest)
        if cache == local:
            raise ValueError('目标路径与分片缓存冲突')
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        if _link(cache.lstat()):
            raise ValueError('拒绝分片缓存链接')

        def fetch(i, expected):
            part = cache / str(i)
            if os.path.lexists(part):
                info = part.lstat()
                if _link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError('拒绝分片链接或特殊文件')
            if part.is_file() and part.stat().st_size <= 4 * 1024**2:
                data = part.read_bytes()
                if hashlib.sha256(data).hexdigest() == expected:
                    return data
            reply = api('GET', prefix + str(i) + '?type=file&format=base64')
            data = base64.b64decode(''.join(reply['content'].split()), validate=True)
            if not 0 < len(data) <= 4 * 1024**2:
                raise IOError('下载分片长度异常')
            if hashlib.sha256(data).hexdigest() != expected:
                raise IOError(f'下载分片 {i} 校验失败')
            with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
                tmp.write(data)
            os.replace(tmp.name, part)
            return data

        result = _receive(local, manifest, fetch)
        try:
            for i in range(len(manifest[2])):
                (cache / str(i)).unlink(missing_ok=True)
            cache.rmdir()
        except OSError as exc:
            warnings.warn(f'本地分片缓存清理失败 {exc}')
        return result
    finally:
        _cleanup(run)
