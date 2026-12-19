"""Measure warmed batch-one CPU inference and compare B against its ONNX export."""
from io import BytesIO
from platform import processor
from time import perf_counter

import numpy as np
import torch
from torch import nn

from ai_model.inference.openecg_features import HEAD_INDEX


class RhythmScorer(nn.Module):
    def __init__(self, codec, params):
        super().__init__()
        self.codec = codec
        self.linear = params is not None
        if self.linear:
            for key in ('mean', 'scale', 'coef', 'intercept', 'class_bias'):
                self.register_buffer(key, torch.from_numpy(params[key].astype(np.float64)))
        else:
            self.register_buffer('label_indices', torch.tensor(HEAD_INDEX))

    def forward(self, window):
        lead = torch.zeros(window.shape[0], dtype=torch.long, device=window.device)
        if not self.linear:
            return self.codec(window, lead)[-1].mean(dim=1).index_select(1, self.label_indices)

        pooled = []

        def capture(_module, inputs):
            pooled.append(inputs[0].mean(dim=1))

        handle = self.codec.rhythm_sample.register_forward_pre_hook(capture)
        try:
            self.codec(window, lead)
        finally:
            handle.remove()
        # Match the deployment's float32 storage after each StandardScaler step.
        standardized = (pooled[0].double() - self.mean).float()
        standardized = (standardized.double() / self.scale).float()
        return standardized.double() @ self.coef.T + self.intercept + self.class_bias


def export_onnx(scorer, sample, threads):
    import onnxruntime as ort

    stream = BytesIO()
    fastpath = torch.backends.mha.get_fastpath_enabled()
    torch.backends.mha.set_fastpath_enabled(False)
    try:
        with torch.no_grad():
            torch.onnx.export(scorer, (sample,), stream, input_names=['waveform'],
                              output_names=['scores'], opset_version=17, dynamo=False,
                              external_data=False)
    finally:
        torch.backends.mha.set_fastpath_enabled(fastpath)

    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    model = stream.getvalue()
    session = ort.InferenceSession(model, sess_options=options, providers=['CPUExecutionProvider'])
    return model, session, ort.__version__


def benchmark(windows, variants, *, current, runs, threads, use_onnx):
    import openecg

    codec = openecg.load_codec()
    scorers = {name: RhythmScorer(codec, params).eval() for name, params in variants.items()}
    torch_version = torch.__version__
    report = {
        'scope': 'rank normalization plus batch-one scoring; warmed CPU, no loading or file I/O',
        'cpu': processor(),
        'torch_version': torch_version,
        'threads': threads,
        'codec_parameter_count': sum(param.numel() for param in codec.parameters()),
    }
    onnx_model = None

    def normalized(signal):
        return openecg.rank_normalize(signal).astype(np.float32)[None, :]

    def run_torch(scorer, signal):
        with torch.inference_mode():
            return scorer(torch.from_numpy(normalized(signal))).numpy()

    def run_onnx(signal):
        return session.run(['scores'], {'waveform': normalized(signal)})[0]

    predictors = {
        name: lambda signal, scorer=scorer: run_torch(scorer, signal)
        for name, scorer in scorers.items()
    }
    test_count = min(len(windows), 24)
    examples = windows[np.linspace(0, len(windows) - 1, test_count, dtype=int)]
    if use_onnx:
        onnx_model, session, ort_version = export_onnx(
            scorers[current], torch.from_numpy(normalized(examples[0])), threads,
        )
        expected = np.concatenate([predictors[current](signal) for signal in examples])
        actual = np.concatenate([run_onnx(signal) for signal in examples])
        if not np.isfinite(actual).all():
            raise ValueError('ONNX returned non-finite scores.')
        parity = {
            'onnxruntime_version': ort_version, 'model_file_bytes': len(onnx_model),
            'records': test_count, 'matched_labels': int((actual.argmax(1) == expected.argmax(1)).sum()),
            'max_score_delta': float(np.abs(actual - expected).max()),
            'all_scores_close': bool(np.allclose(actual, expected, rtol=1e-4, atol=1e-4)),
        }
        report['onnx_parity'] = parity
        predictors[f'{current}_onnx'] = run_onnx

    for predict in predictors.values():
        for signal in examples[:3]:
            predict(signal)
    timings = {name: [] for name in predictors}
    order = list(predictors)
    for i in range(runs):
        signal = examples[i % test_count]
        start_index = i % len(order)
        for name in order[start_index:] + order[:start_index]:
            start = perf_counter()
            predictors[name](signal)
            timings[name].append((perf_counter() - start) * 1000)
    report['benchmarks'] = {
        name: {'calls': runs, 'median_ms': float(np.median(values)),
               'p95_ms': float(np.percentile(values, 95))}
        for name, values in timings.items()
    }
    report['timing_windows'] = test_count
    return report, onnx_model
