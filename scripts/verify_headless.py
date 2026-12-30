"""Reproduce the authenticated end-to-end test. One short GPU allocation."""
import csv
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from csv_example import generate
from tongji import record_path

ROOT = Path(__file__).resolve().parent
TARGET = []


def invoke(*args, check=True):
    command = [sys.executable, '-B', '-u', str(ROOT/'tongji.py'), *map(str,args), '--headless']
    lines = []
    with subprocess.Popen(command, env=dict(os.environ,PYTHONIOENCODING='utf-8'),
                          stdout=subprocess.PIPE, encoding='utf-8') as proc:
        for line in proc.stdout:
            print(line, end='',flush=True)
            lines.append(line)
    if check and proc.returncode:
        raise SystemExit(proc.returncode)
    return proc.returncode, ''.join(lines)


def main(existing):
    record_path(Path.cwd(),'new')
    if existing:
        _, before = invoke('status', *TARGET)
        if '已停止' not in before:
            raise SystemExit('测试实例尚未停止')
    with tempfile.TemporaryDirectory(prefix='tongji-example-') as tmp:
        data = Path(tmp)/'example.csv'
        generate(data)
        digest = hashlib.sha256(data.read_bytes()).hexdigest()
        _, upload = invoke('upload','--data',data,'--upload-timeout','180')
        match = re.search(r'--remote-data (tj-[a-f0-9]+\.csv) --digest ([a-f0-9]{64})',upload)
        if not match or digest!=match[2]:
            raise SystemExit('无法验证上传记录')
        dest=Path.cwd()/'artifacts'/'tongji-gpu'
        try:
            _, trained=invoke('run',*TARGET,'--test','--script',ROOT/'csv_example.py','--remote-data',match[1],
                              '--digest',digest,'--timeout','180','--out',dest)
        finally:
            if existing:
                _, after = invoke('status',*TARGET)
                if '已停止' not in after:
                    raise SystemExit('请立即检查 GPU 实例状态！')
        if not existing and '已确认删除测试实例' not in trained:
            raise SystemExit('请检查测试实例是否已删除')
        if not ('samples 80000 GPU' in trained and digest in trained and '权重校验一致' in trained):
            raise SystemExit('未收到全部训练校验结果')
        pt=re.search(r'output/(pw-[a-f0-9]+\.pt)',trained)
        if not pt:
            raise SystemExit('未收到模型文件名')
        import torch
        model = torch.nn.Linear(8,2)
        model.load_state_dict(torch.load(dest/pt[1],map_location='cpu',weights_only=True))
        with data.open(encoding='utf-8') as f:
            rows = torch.tensor([[float(v) for v in row] for row in csv.reader(f)])
        with torch.no_grad():
            scores = model(rows[:,:8])
            if not torch.isfinite(scores).all():
                raise SystemExit('非有限输出')
            acc = (scores.argmax(1)==rows[:,8]).float().mean().item()
        print(f'本机加载成功，训练集准确率 {acc:.2%}。模型位置 {dest/pt[1]}')

if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task',help='新任务名，指定旧实例时用于核对')
    parser.add_argument('--instance',help='指定旧实例 ID')
    args=parser.parse_args()
    if not (args.task or args.instance):
        parser.error('需要 --task 或 --instance')
    if args.task:
        TARGET.extend(['--task',args.task])
    if args.instance:
        TARGET.extend(['--instance',args.instance])
    main(bool(args.instance))

