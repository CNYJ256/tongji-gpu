"""Example dataset: eight numeric features and one binary label, no header."""
import csv
import os
import random
import sys
from pathlib import Path


def generate(path):
    rng = random.Random(218)
    with path.open('x', encoding='utf-8', newline='') as f:
        out = csv.writer(f)
        for _ in range(80000):
            x = [rng.uniform(-1, 1) for _ in range(8)]
            out.writerow([f'{v:.6f}' for v in x] + [int(x[0] > x[1])])
    print(path, path.stat().st_size, 'bytes')


def train():
    import numpy as np
    import torch
    data = np.loadtxt(os.environ['TONGJI_DATA'], dtype=np.float32, delimiter=',')
    assert data.ndim == 2 and data.shape[1] == 9
    torch.manual_seed(21)
    x = torch.tensor(data[:, :8], device='cuda')
    y = torch.tensor(data[:, 8], dtype=torch.long, device='cuda')
    model = torch.nn.Linear(8, 2).cuda()
    opt = torch.optim.AdamW(model.parameters(), lr=0.1)
    print('samples', len(x), 'GPU', torch.cuda.get_device_name(0), flush=True)
    for i in range(31):
        opt.zero_grad()
        loss = torch.nn.functional.cross_entropy(model(x), y)
        loss.backward()
        opt.step()
        if i % 10 == 0:
            print('step', i, 'loss', float(loss), flush=True)
    torch.save(model.state_dict(), os.environ['TONGJI_OUTPUT'])


if __name__ == '__main__':
    if 'TONGJI_DATA' in os.environ:
        train()
    elif len(sys.argv) == 2:
        generate(Path(sys.argv[1]))
    else:
        raise SystemExit('Usage: python csv_example.py example.csv')
