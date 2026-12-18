"""Reproduce H27 CPU timings on the repository fixtures."""
import json
import os
from pathlib import Path
import platform
from statistics import median
import sys
from time import perf_counter_ns

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ai_model.inference import h27
from ai_model.inference.edge_adapter import EdgeClassifier
from ai_model.inference.edge_worker import MODULE, VENDOR, verify_assets


def benchmark():
    verify_assets()
    sys.path[:0] = [str(VENDOR), str(MODULE)]
    import torch
    from model.cnn_fourclass.network import hand_features, load_model
    from ai_model.inference.h27.int8_reference import Int8Reference
    torch.set_num_threads(4)
    model = load_model(0)
    ref = Int8Reference({k: v.numpy() for k, v in model.state_dict().items()})
    z = np.load(VENDOR / 'model/cnn_fourclass/assets/golden_0.npz')
    hand = hand_features(z['x'], z['rr'], z['background'], z['history_count'])
    inputs = [z['x'], z['rr'], hand, z['history_rr']]
    packed = np.column_stack(inputs).astype(np.float32)
    tensors = [torch.from_numpy(a.astype(np.float32)) for a in inputs]
    q, f = h27.Kernel(), h27.Kernel(False)
    y = q(packed)
    expected = np.stack([ref.forward(row) for row in packed])
    np.testing.assert_allclose(y, expected, atol=2e-5, rtol=0)
    np.testing.assert_allclose(f(packed), z['logits'], atol=1e-4, rtol=0)
    report = dict(cpu=platform.processor(), python=platform.python_version(),
                  numpy=np.__version__, torch=torch.__version__,
                  golden=dict(n=len(y), reference_max_error=float(abs(y-expected).max()),
                              fp32_max_error=float(abs(y-z['logits']).max()),
                              agreement=int(sum(y.argmax(1)==z['logits'].argmax(1)))))
    with torch.no_grad():
        calls = dict(torch=lambda: model(*(a[:1] for a in tensors)),
                     native_fp32=lambda: f(packed[:1]), int8=lambda: q(packed[:1]))
        timings = {key: [] for key in calls}
        for i in range(32):
            for key, call in calls.items():
                start = perf_counter_ns()
                for _ in range(100):
                    call()
                if i >= 2:
                    timings[key].append((perf_counter_ns()-start)/100000)
    report['beat_us'] = {k: round(median(v),3) for k,v in timings.items()}
    print(report, file=sys.stderr, flush=True)
    for path in [MODULE/'examples/synthetic500.csv', ROOT/'csv/ptbxl_00001_lead_II_500Hz_10s.csv']:
        samples = np.loadtxt(path, skiprows=int(path.name.startswith('ptbxl'))).tolist()
        data = dict(waveform=samples, sample_rate_hz=500, unit='mV')
        runs = {key: [] for key in calls}
        items = {}
        keys = list(calls)
        for i in range(6):
            for key in keys[i%3:]+keys[:i%3]:
                os.environ['ECG_CNN_BACKEND'] = key
                result = EdgeClassifier().predict(data)
                if result['status'] != 'classified' or result['cnn_backend'] != key:
                    raise RuntimeError(result['explanation'])
                if i:
                    runs[key].append(result['inference_ms'])
                items[key] = result['beats']['items']
        differences = []
        for a,b,c in zip(*items.values(), strict=True):
            assert len({(r['r_sample500'],r['valid']) for r in (a,b,c)}) == 1
            assert a['label'] == b['label']
            if a['label'] != c['label']:
                differences.append([a['r_sample500'],a['label'],c['label']])
        report[path.name] = dict(valid=sum(r['valid'] for r in items['torch']),
                                 changed=differences, runs_ms=runs,
                                 median_ms={k: median(v) for k,v in runs.items()})
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    benchmark()
