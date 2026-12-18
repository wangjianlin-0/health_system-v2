"""Export H27 fold 0 in kernel order. No calibration or retraining."""
from pathlib import Path
import hashlib
import numpy as np
import torch
from int8_reference import Int8Reference

HERE = Path(__file__).resolve().parent
asset = HERE.parents[1] / 'vendor/ecg_edge/model/cnn_fourclass/assets/fold_0.pt'
if hashlib.sha256(asset.read_bytes()).hexdigest() != '16d56a6b1065df35f3e11c4cc285055b421978bd451d5da1b72df8f1744fcfc7':
    raise ValueError('Expected frozen H27 fold 0')
state = {k: v.numpy() for k, v in torch.load(asset, map_location='cpu', weights_only=True).items()}
ref = Int8Reference(state)
layers = ['wave.0'] + [f'wave.{b}.body.{c}' for b in (3,4,5) for c in (0,3)]
layers += ['rr.0','head.0','head.3']
for quantized, filename in [(True,'w8.bin'), (False,'fp32.bin')]:
    arrays = [state['rr_mean'], state['rr_std']]
    for name in layers:
        key = name + '.weight'
        w = state[key]
        if quantized:
            w, scale = ref.weights[key]
            arrays.append(scale)
        if w.ndim == 3:
            # Flatten time then channel. Each VNNI lane consumes four adjacent bytes.
            w = w.transpose(0,2,1).reshape(16,-1)
            if quantized:
                w = np.pad(w, ((0,0),(0,-w.shape[1] % 4))).reshape(16,-1,4).transpose(1,0,2)
            else:
                w = w.T
        else:
            arrays.append(state[name+'.bias'])
        arrays.append(w)
    data = b''.join(x.tobytes() for x in arrays)
    (HERE / filename).write_bytes(data)
    print(filename, len(data), hashlib.sha256(data).hexdigest())
