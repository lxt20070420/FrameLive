from collections import deque
from math import ceil
from threading import Lock
from time import perf_counter


class Metrics:
    """Two-second rolling statistics, isolated per capture session."""
    def __init__(self):
        self.start = perf_counter()
        self.lock = Lock()
        self.samples = {k: deque(maxlen=4096) for k in ('capture','detect','paint')}

    def add(self, key, now, *values):
        with self.lock:
            self.samples[key].append((now, *values))

    def snapshot(self):
        with self.lock:
            now = perf_counter()
            span = min(2., now-self.start)
            if span < .25:
                return {}
            rows = {k: [r for r in v if r[0] > now-2] for k,v in self.samples.items()}
        out = {k: round(len(v)/span,1) for k,v in rows.items()}
        for key, fields in [('capture',('resize','overwrite')),
                            ('detect',('wait','convert','model','filter','pipeline')),
                            ('paint',('draw','total'))]:
            if not rows[key]:
                continue
            for i, field in enumerate(fields,1):
                if i>=len(rows[key][0]):break
                vals = sorted(row[i] for row in rows[key])
                if field == 'overwrite':
                    out[field] = round(100*sum(vals)/len(vals),1)
                else:
                    out[field] = [round(1000*vals[ceil(len(vals)*q)-1],2) for q in (.5,.95)]
        return out
