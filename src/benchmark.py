"""Offline, batch-one, fixed 640x640 centre crop. No camera, display, serial or UDP."""
import argparse
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
from detector import ROOT, RED_SIZES, detect, load_red




def samples(video):
    if not video:
        rng = np.random.default_rng(42)
        return [rng.integers(0,256,(1080,1920,3),dtype=np.uint8) for _ in range(12)]
    cap = cv2.VideoCapture(str(video))
    frames = []
    try:
        stride = max(1,int(cap.get(cv2.CAP_PROP_FRAME_COUNT))//48)
        for i in range(48):
            if stride > 1:
                cap.set(cv2.CAP_PROP_POS_FRAMES,i*stride)
            ok,frame = cap.read()
            if not ok:
                break
            frames.append(frame)
    finally:
        cap.release()
    if not frames:
        raise ValueError('没有可读的视频帧')
    return frames


def hardware(index):
    try:
        cmd = (['sysctl','-n','machdep.cpu.brand_string'] if sys.platform=='darwin' else
               ['nvidia-smi','-i',str(index),'--query-gpu=name','--format=csv,noheader'])
        return subprocess.check_output(cmd,timeout=4,text=True).strip()
    except (OSError,subprocess.SubprocessError):
        return platform.machine()


def run(video=None, progress=print, rounds=3, iterations=240, warmup=40):
    frames = samples(video)
    index = int(os.getenv('FRAME_GPU','0'))
    report = dict(system=platform.system(), device=hardware(index),
                  source='video' if video else 'synthetic', wh=list(frames[0].shape[1::-1]),
                  samples=len(frames), warmup=warmup, rounds=rounds, frames_per_round=iterations,
                  measured='fixed 640x640 center crop + resize/pad + preprocess + inference + decode/NMS', models=[])
    models = {}
    times = {n:[] for n in RED_SIZES}
    rates = {n:[] for n in RED_SIZES}

    def process(model,i):
        return detect(model,frames[i%len(frames)],.35,head_threshold=.35,head_size=90,
                      cuda_preprocess=True)

    for n in RED_SIZES:
        progress(f'加载并预热 {n} × {n} …')
        models[n] = load_red(index,n)
        for i in range(warmup):
            process(models[n],i)
    for r in range(rounds):
        for n in RED_SIZES[r%3:] + RED_SIZES[:r%3]:
            model = models[n]
            progress(f'第 {r+1}/{rounds} 轮  ·  {n}  ·  {model.backend}')
            for i in range(5):
                process(model,i)
            begin = perf_counter()
            for i in range(iterations):
                start = perf_counter()
                process(model,i)
                times[n].append(1000*(perf_counter()-start))
            rates[n].append(iterations/(perf_counter()-begin))
    for n,model in models.items():
        report['models'].append(dict(size=n,backend=model.backend,
            cuda_preprocess=getattr(model.session,'preprocessor',None) is not None,
            fps=round(float(np.median(rates[n])),2),
            rounds_fps=[round(x,2) for x in rates[n]],
            p50_ms=round(float(np.percentile(times[n],50)),3),
            p95_ms=round(float(np.percentile(times[n],95)),3)))
    report['models'].sort(key=lambda m:m['fps'],reverse=True)
    dest = ROOT/('benchmark-mac.json' if sys.platform=='darwin' else 'benchmark-win.json')
    dest.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    return report


def summary(report):
    lines = [f"{r['size']} × {r['size']}    {r['fps']:.1f} FPS    P95 {r['p95_ms']:.2f} ms    {r['backend']}"
             for r in report['models']]
    return '\n'.join([report['device'],*lines,'各轮 FPS 取中位数，不含采集、视频解码和绘制。'])


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--video',type=Path)
    args = parser.parse_args()
    print(summary(run(args.video)))
