"""Prepare paired local ECG features for the teacher/student training experiment."""
import argparse
from hashlib import sha256
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import butter, filtfilt, iirnotch
import torch
import wfdb

from ai_model.eval.openecg_fourclass_experiment import read_manifest
from ai_model.inference.openecg_distilled import extract_student_features
from ai_model.inference.openecg_fourclass import CODEC_SHA256


LEADS = ('I', 'II', 'III', 'AVR', 'AVL', 'AVF', 'V1', 'V2', 'V3', 'V4', 'V5', 'V6')
FOUNDER_SHA256 = 'ee199f3781f4ae1f732973267f003da0a759ea12bddb0dd28a77faa60aca7997'


def paired_waveforms(rows, records_root, all_leads=True):
    waves = []
    for row in rows:
        path = Path(row['record_path'])
        if path.is_absolute() or '..' in path.parts:
            raise ValueError(f'Invalid record path {path}')
        absolute = records_root / path
        signal_suffix = '.dat' if absolute.with_suffix('.dat').is_file() else '.mat'
        for suffix, key in (('.hea', 'header_sha256'), (signal_suffix, 'signal_sha256')):
            if key in row and sha256(absolute.with_suffix(suffix).read_bytes()).hexdigest() != row[key]:
                raise ValueError(f'Changed frozen record: {absolute}')
        record = wfdb.rdrecord(str(absolute))
        names = [name.strip().upper() for name in record.sig_name]
        indices = [names.index(name) for name in (LEADS if all_leads else ('II',))]
        if record.fs != 500 or record.sig_len < 5000 or any(record.units[i].lower() != 'mv' for i in indices):
            raise ValueError(f'Expected a physical 500 Hz, ten-second ECG: {absolute}')
        start = (record.sig_len - 5000) // 2
        waveform = record.p_signal[start:start + 5000, indices].T.astype(np.float32)
        if not np.isfinite(waveform).all():
            raise ValueError(f'Non-finite ECG: {absolute}')
        waves.append(waveform)
    waveform = np.stack(waves)
    return waveform if all_leads else np.ascontiguousarray(waveform[:, 0])


def founder_preprocess(waveform):
    # Match the public fine-tuning recipe: 50-Hz notch, 0.67–40 Hz bandpass,
    # 0.4-second median baseline removal, then global sample z-score.
    x = waveform.astype(np.float64)
    b, a = iirnotch(50, 30, 500)
    x = filtfilt(b, a, x, axis=-1)
    b, a = butter(4, [0.67, 40], btype='bandpass', fs=500)
    x = filtfilt(b, a, x, axis=-1)
    # Rolling median uses explicit zero padding, equivalent to scipy.signal.medfilt.
    padded = np.pad(x, ((0, 0), (100, 100)))
    baseline = pd.DataFrame(padded.T).rolling(201, center=True).median().iloc[100:-100].to_numpy().T
    x -= baseline
    return ((x - x.mean()) / (x.std() + 1e-8)).astype(np.float32)


def load_founder(directory):
    source = directory / 'net1d.py'
    asset = directory / '12_lead_ECGFounder.pth'
    provenance = json.loads((directory / 'sources.json').read_text())
    for path in (source, asset):
        digest = sha256(path.read_bytes()).hexdigest()
        if digest != provenance[path.name]['sha256']:
            raise ValueError(f'Model asset changed: {path}')
        if path == asset and digest != FOUNDER_SHA256:
            raise ValueError('Unexpected official ECGFounder checkpoint.')
    module = importlib.util.spec_from_file_location('ecgfounder_net1d', source)
    architecture = importlib.util.module_from_spec(module)
    module.loader.exec_module(architecture)
    model = architecture.Net1D(
        in_channels=12, base_filters=64, ratio=1, filter_list=[64, 160, 160, 400, 400, 1024, 1024],
        m_blocks_list=[2, 2, 2, 3, 3, 4, 4], kernel_size=16, stride=2, groups_width=16,
        n_classes=150, use_bn=False, use_do=False, return_features=True,
    )
    # Permit only the known NumPy scalar/dtype metadata in the official checkpoint.
    scalar = np._core.multiarray.scalar
    safe = [(scalar, 'numpy.core.multiarray.scalar'), scalar, np.dtype,
            type(np.dtype(np.float32)), type(np.dtype(np.float64)), type(np.dtype(np.int64))]
    with torch.serialization.safe_globals(safe):
        checkpoint = torch.load(asset, map_location='cpu', weights_only=True, mmap=True)
    model.load_state_dict(checkpoint['state_dict'], strict=True)
    del checkpoint
    model.requires_grad_(False)
    return model.eval()


def prepare(kind, manifest_path, records_root, output, founder_dir, threads, batch_size):
    rows, _, manifest_hash = read_manifest(manifest_path, ('train', 'validation'))
    labels = np.array([row['label'] for row in rows])
    train = np.array([row['split'] == 'train' for row in rows])
    torch.set_num_threads(threads)
    torch.set_num_interop_threads(1)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    common = {'labels': labels, 'train': train, 'manifest_sha256': manifest_hash,
              'record_ids': np.array([str(row['record_id']) for row in rows])}
    if kind == 'student':
        signals = paired_waveforms(rows, records_root, all_leads=False)
        embeddings, statistics, native = [], [], []
        for start in range(0, len(signals), 64):
            h, sums, raw = extract_student_features(signals[start:start + 64], batch_size=batch_size)
            embeddings.append(h)
            statistics.append(sums)
            native.append(raw)
            print('Cached student records:', min(start + 64, len(signals)), flush=True)
        np.savez_compressed(output, **common, codec_sha256=CODEC_SHA256,
                            embedding=np.concatenate(embeddings), statistics=np.concatenate(statistics),
                            native=np.concatenate(native))
    else:
        model = load_founder(founder_dir)
        signals = paired_waveforms(rows, records_root)
        embeddings = []
        with torch.inference_mode():
            for start in range(0, len(signals), batch_size):
                batch = np.stack([founder_preprocess(waveform) for waveform in signals[start:start + batch_size]])
                _, embedding = model(torch.from_numpy(batch))
                embeddings.append(embedding.cpu().numpy())
                if start % (batch_size * 5) == 0:
                    print('Cached teacher records:', min(start + batch_size, len(signals)), flush=True)
        np.savez_compressed(output, **common, teacher_sha256=FOUNDER_SHA256, embedding=np.concatenate(embeddings))
    print('Saved feature cache:', output, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=('student', 'teacher'))
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--records-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--founder-dir', type=Path)
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--batch-size', type=int, default=8)
    args = parser.parse_args()
    if args.kind == 'teacher' and args.founder_dir is None:
        parser.error('Teacher cache requires the official model assets.')
    if args.threads < 1 or args.batch_size < 1:
        parser.error('Positive threads and batch size required.')
    prepare(args.kind, args.manifest, args.records_root, args.output, args.founder_dir, args.threads, args.batch_size)


if __name__ == '__main__':
    main()
