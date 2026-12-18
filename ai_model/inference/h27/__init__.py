"""Windows x64 H27 backend. The frozen vendor files remain unchanged."""
import ctypes as ct
import hashlib
from pathlib import Path
import sys
import numpy as np

HERE = Path(__file__).resolve().parent
SHA = {
    'h27.dll': 'a6f3ac87d69c517cce672f72ee26300e8fe03694fc391f487596eae527532125',
    'w8.bin': '5faf3704f6bc8ab416ae677a6c05dca2ed42af2677ed8ad7c143fa549d88e751',
    'fp32.bin': '9ad4bde0a62c1f562dd8e551fe68464b4e229cea807969798a73cba910e01626',
}


def supported():
    try:
        from numpy._core._multiarray_umath import __cpu_features__ as cpu
    except ImportError:
        return False
    return sys.platform == 'win32' and all(cpu.get(k) for k in (
        'AVX512F', 'AVX512VL', 'AVX512BW', 'AVX512DQ', 'AVX512VNNI'))


class Kernel:
    def __init__(self, quantized=True):
        if not supported():
            raise RuntimeError('需要 Windows x64 和 AVX-512 VNNI')
        name = 'w8.bin' if quantized else 'fp32.bin'
        for file in ('h27.dll', name):
            data = (HERE / file).read_bytes()
            if hashlib.sha256(data).hexdigest() != SHA[file]:
                raise RuntimeError('H27 资产校验失败 ' + file)
        self.weights = data
        self.quantized = quantized
        self.infer = ct.CDLL(str(HERE / 'h27.dll')).infer
        self.infer.argtypes = [ct.c_char_p, ct.c_void_p, ct.c_void_p, ct.c_int, ct.c_int]
        self.infer.restype = None

    def __call__(self, packed):
        x = np.ascontiguousarray(packed, np.float32)
        if x.ndim != 2 or x.shape[1] != 261 or not np.isfinite(x).all():
            raise ValueError('要求每拍 261 项有限输入')
        y = np.empty((len(x), 4), np.float32)
        self.infer(self.weights, x.ctypes.data, y.ctypes.data, len(x), self.quantized)
        if not np.isfinite(y).all():
            raise ValueError('H27 非有限输出')
        return y


# Same causal RR history as vendor/ecg_edge/model/cnn_fourclass/network.py.
def history(positions):
    intervals = np.diff(positions).astype(float)
    out = np.zeros((len(positions), 8), np.float32)
    for i, delta in enumerate(intervals):
        med = np.median(intervals[max(0, i-32):i]) if i else delta
        recent = intervals[max(0, i-7):i+1]
        out[i+1, -len(recent):] = np.clip(recent / med, 0, 4) / 4
    return out


def classify(samples, quantized):
    from scipy.signal import lfilter
    from ecg_model.pipeline import _features
    from ecg_model.ecg_relative_features import relative_features

    kernel = Kernel(quantized)
    x = np.asarray(samples, np.float64)
    if x.ndim != 1 or not 1000 <= len(x) <= 200000 or not np.isfinite(x).all():
        raise ValueError('要求 500 Hz 单导联有限 mV 输入')
    a = 500 / (500 + np.pi)
    filtered = lfilter([a, -a], [1, -a], x, zi=[-a*x[0]])[0]
    codes = np.copysign(np.floor(np.abs(filtered * 4096) + .5), filtered)
    record = _features(np.clip(codes, -32768, 32767).astype('<i2'))
    ok = record['valid']
    logits = np.full((len(ok), 4), np.nan, np.float32)
    prediction = np.full(len(ok), -1, np.int64)
    if ok.any():
        wave, rr, background, count = (record[k][ok] for k in ('x','rr','background','history_count'))
        hand, _ = relative_features(wave, rr, background, count)
        hist = history(record['positions500'])[ok]
        logits[ok] = kernel(np.column_stack((wave, rr, hand, hist)))
        prediction[ok] = logits[ok].argmax(1)
    return dict(record, logits=logits, prediction=prediction,
                clipped_samples=int(np.count_nonzero((codes < -32768) | (codes > 32767))))
