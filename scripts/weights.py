"""Bounded-memory transfer through the Notebook contents API."""
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile


def export_weights(target):
    # This function is also sent to the remote Python 3.10 kernel verbatim.
    import hashlib
    import json
    from pathlib import Path

    size = target.stat().st_size
    if not size:
        raise ValueError('权重为空')
    if size <= 16 * 1024**2:
        return 'file', hashlib.sha256(target.read_bytes()).hexdigest()
    folder = Path.home() / 'my-files' / target.stem
    folder.mkdir()
    print('权重分片目录', folder, flush=True)
    total = hashlib.sha256()
    parts = []
    with target.open('rb') as src:
        while block := src.read(8 * 1024**2):
            with (folder / f'{len(parts):06d}.part').open('xb') as part:
                part.write(block)
            parts.append(hashlib.sha256(block).hexdigest())
            total.update(block)
    manifest = json.dumps(dict(size=size, sha256=total.hexdigest(), parts=parts)).encode()
    (folder / 'manifest.json').write_bytes(manifest)
    return 'parts', hashlib.sha256(manifest).hexdigest()


def receive_weights(api, path, mode, digest):
    """Only publish a complete verified file. Never use filenames from the manifest."""
    def fetch(name, expected):
        result = api('GET', 'contents/' + name + '?type=file&format=base64')
        data = base64.b64decode(result['content'])
        if hashlib.sha256(data).hexdigest() != expected:
            raise IOError('权重校验失败 ' + name)
        return data

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        partial = Path(tmp) / path.name
        if mode == 'file':
            partial.write_bytes(fetch('output/' + path.name, digest))
        elif mode == 'parts':
            prefix = 'my-files/' + path.stem + '/'
            manifest = json.loads(fetch(prefix + 'manifest.json', digest))
            total = hashlib.sha256()
            with partial.open('xb') as dst:
                for i, expected in enumerate(manifest['parts']):
                    block = fetch(prefix + f'{i:06d}.part', expected)
                    total.update(block)
                    dst.write(block)
                    if (i + 1) % 16 == 0:
                        print('已校验分片', i + 1, '/', len(manifest['parts']), flush=True)
            if partial.stat().st_size != manifest['size'] or total.hexdigest() != manifest['sha256']:
                raise IOError('合并权重大小或 SHA-256 不一致')
        else:
            raise ValueError('未知权重传输方式')
        # Atomic, no overwrite even if another process created path during transfer.
        os.link(partial, path)
    print('权重校验一致', path, path.stat().st_size, 'bytes', flush=True)
