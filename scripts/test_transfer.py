"""Offline tests for both local and generated kernel-side transfer helpers."""
import base64
import contextlib
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import transfer as t


def digest(data):
    return hashlib.sha256(data).hexdigest()


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.target = self.base / 'result'

    def test_round_trip(self):
        def execute(code):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                exec(code, {})
            return out.getvalue()

        def api(method, path, data=None):
            part = self.base / path.split('?')[0].removeprefix('contents/')
            if method == 'PUT':
                part.write_bytes(base64.b64decode(data['content']))
            else:
                return {'content': base64.encodebytes(part.read_bytes()).decode()}

        (self.base / 'my-files').mkdir()
        project = self.base / 'env' / 'project'
        project.mkdir(parents=True)
        (project / 'empty').mkdir()
        (project / '中文').touch()
        (project / 'notebook-example.py').write_bytes(b'ok')
        for name in ('.tongji-jobs/status.json', '.tongji-gpu/jobs/id.json',
                     '.ssh/config', '.env.prod', 'id_rsa', '.git-credentials',
                     'custom/pyvenv.cfg', 'custom/lib/file', '.aws/config',
                     '.cache/huggingface/token-file', 'notebook-123.json',
                     '.venv/bin/python', '.tongji-venv/.ready', 'secrets.json'):
            path = project / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.touch()
            with self.subTest(name=name), self.assertRaises(ValueError):
                t._pack(path, None)
        with patch.object(Path, 'home', return_value=self.base):
            sha = t.upload(api, execute, project, 'code/tmp')
            self.assertEqual(t.download(api, execute, 'code/tmp', self.target), sha)
            self.assertEqual(sorted(p.name for p in self.target.iterdir()),
                             ['empty', 'notebook-example.py', '中文'])
            self.assertTrue((self.target / 'empty').is_dir())
            self.assertEqual((self.target / '中文').read_bytes(), b'')
            self.assertEqual((self.target / 'notebook-example.py').read_bytes(), b'ok')
            for obj in ('中文', 'empty'):
                t.upload(api, execute, project / obj, 'code/' + obj)
                t.download(api, execute, 'code/' + obj, self.base / obj)
            self.assertEqual((self.base / '中文').read_bytes(), b'')
            self.assertTrue((self.base / 'empty').is_dir())

    def test_manifest_and_content(self):
        sha = digest(b'ok')
        for manifest in ([], [0, sha, []], [False, ['a']*64, []], [True, sha, []],
                         [False, sha, {}], [False, sha, ['../']], [False, sha, []]):
            with self.assertRaises(ValueError):
                t.download(None, lambda _: json.dumps(manifest), 'code/file', self.target)
        self.assertEqual(list(self.base.iterdir()), [])
        for overall, part in ((sha, digest(b'x')), (digest(b'x'), sha)):
            with self.assertRaises(IOError):
                t._receive(self.target, (False, overall, [part]), lambda *_: b'ok')
            self.assertFalse(self.target.exists())

    def test_archive(self):
        for name, kind in (('../escape', b'0'), ('/absolute', b'0'), ('a\\b', b'0'),
                           ('.git', b'5'), ('.env', b'0'),
                           ('C:escape', b'0'), ('NUL.txt', b'0'), ('bad', b'2'),
                           ('bad', b'1'), ('bad', b'6')):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode='w') as archive:
                item = tarfile.TarInfo(name)
                item.type = kind
                archive.addfile(item)
            sha = digest(buf.getvalue())
            with self.subTest(name=name, kind=kind), self.assertRaises(ValueError):
                t._receive(self.target, (True, sha, [sha]), lambda *_: buf.getvalue())
            self.assertFalse(self.target.exists())
        for name in ('code/../escape', 'code//bad', 'output/link:stream', 'bad/root'):
            with self.assertRaises(ValueError):
                t._path(name)

    def test_no_replace(self):
        sha = digest(b'a')
        def race(*_):
            self.target.write_bytes(b'original')
            return b'a'
        with self.assertRaises(FileExistsError):
            t._receive(self.target, (False, sha, [sha]), race)
        with self.assertRaises(FileExistsError):
            t.download(None, None, 'code/file', self.target)
        self.assertEqual(self.target.read_bytes(), b'original')

    @patch('ctypes.get_errno', return_value=errno.EINVAL)
    @patch('ctypes.CDLL')
    def test_mount_fallback(self, libc, get_errno):
        libc.return_value.renameat2.return_value = -1
        source = self.base / 'source'
        (source / 'empty').mkdir(parents=True)
        (source / 'large').write_bytes(b'a' * (1024**2 + 1))
        (source / 'small').touch()
        t._publish_linux(source, self.target)
        self.assertTrue((self.target / 'empty').is_dir())
        self.assertEqual((self.target / 'large').read_bytes(), (source / 'large').read_bytes())
        self.assertEqual((self.target / 'small').read_bytes(), b'')
        with self.assertRaises(FileExistsError):
            t._publish_linux(source, self.target)
        for code in (errno.ENOSYS, errno.EOPNOTSUPP):
            get_errno.return_value = code
            target = self.base / str(code)
            t._publish_linux(source / 'large', target)
            self.assertEqual(target.read_bytes(), (source / 'large').read_bytes())
        for code in (errno.EACCES, errno.ENOSPC, errno.EEXIST):
            get_errno.return_value = code
            with self.assertRaises(OSError) as raised:
                t._publish_linux(source, self.base / 'unpublished')
            self.assertEqual(raised.exception.errno, code)
            self.assertFalse((self.base / 'unpublished').exists())

    def test_partial_tree_conflict(self):
        source = self.base / 'source'
        source.mkdir()
        (source / 'item').write_bytes(b'new')
        def raced():
            (self.target / 'item').write_bytes(b'other')
            yield source / 'item'
        with patch.object(Path, 'iterdir', side_effect=raced), self.assertRaises(FileExistsError):
            t._copy_exclusive(source, self.target)
        self.assertEqual((self.target / 'item').read_bytes(), b'other')

    def test_fallback_verifies_saved_file(self):
        source = self.base / 'source'
        source.write_bytes(b'expected')
        with patch.object(Path, 'open', side_effect=[io.BytesIO(b'expected'), io.BytesIO(b'bad')]):
            with self.assertRaisesRegex(IOError, '校验失败'):
                t._copy_exclusive(source, self.target)

    def test_local_relative(self):
        child = self.base / 'child'
        child.mkdir()
        project = self.base / 'transfer-check'
        project.mkdir()
        (project / 'test.py').touch()
        protected = self.base / '.tongji-jobs'
        protected.mkdir()
        previous = Path.cwd()
        try:
            os.chdir(child)
            manifest = t._pack(Path('../transfer-check'), lambda *_: None)
            os.chdir(project)
            self.assertEqual(t._pack(Path('.'), lambda *_: None), manifest)
            os.chdir(protected)
            with self.assertRaises(ValueError):
                t._pack(Path('.'), None)
        finally:
            os.chdir(previous)

    def test_cache(self):
        blocks = [b'a' * (4 * 1024**2), b'b']
        sha = digest(b''.join(blocks))
        manifest = json.dumps([False, sha, list(map(digest, blocks))])
        calls = []
        def api(_, url):
            i = int(url.split('?')[0].split('/')[-1])
            calls.append(i)
            if len(calls) == 2:
                raise InterruptedError()
            return {'content': base64.b64encode(blocks[i]).decode()}
        def attempt():
            return t.download(api, lambda _: manifest, 'code/file', self.target)
        with self.assertRaises(InterruptedError):
            attempt()
        self.assertFalse(self.target.exists())
        cache = self.base / ('.tj-' + sha)
        (cache / '1').write_bytes(b'bad')
        self.assertEqual(attempt(), sha)
        self.assertEqual(calls, [0, 1, 1])
        self.assertFalse(cache.exists())

    def test_links(self):
        link = self.base / 'link'
        folder = self.base / 'real'
        folder.mkdir()
        (folder / 'file').touch()
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(folder), str(link))
        else:
            link.symlink_to(folder)
        with self.assertRaises(ValueError):
            t._pack(link / 'file', None)
        with self.assertRaises(ValueError):
            t.download(None, None, 'code/file', link / 'dst')
        sha = digest(b'a')
        cache = self.base / ('.tj-' + sha)
        cache.mkdir()
        os.link(folder / 'file', cache / '0')
        with self.assertRaises(ValueError):
            t.download(None, lambda _: json.dumps([False, sha, [sha]]), 'code/file', self.target)


if __name__ == '__main__':
    unittest.main()
