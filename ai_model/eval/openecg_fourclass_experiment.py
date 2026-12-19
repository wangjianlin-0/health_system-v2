"""Compare the native codec, frozen four-class readout, and validation-only tuning."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import torch
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix, precision_recall_fscore_support
from sklearn.preprocessing import StandardScaler

from ai_model.eval.openecg_fourclass_timing import benchmark
from ai_model.eval.openecg_train_readout import code_test, score
from ai_model.eval.ptbxl_patient_eval import _load_ptbxl_record
from ai_model.inference.openecg_features import LABELS, features
from ai_model.inference.openecg_fourclass import (
    CODEC_SHA256, READOUT_PATH, READOUT_SHA256, SAMPLE_RATE, WINDOW_SECONDS,
    _codec_path, _load_assets,
)


AVB = LABELS.index('avb')
WINDOW_SAMPLES = SAMPLE_RATE * WINDOW_SECONDS
FROZEN_DEVELOPMENT_SHA256 = 'cfea51be096d14a06618e12a500eecf0f93a31222d687f12c529572439c6ee05'
NATIVE = 'a_native'
LINEAR_ONLY = 'b_without_bias'
CURRENT = 'b_current'
TUNED = 'c_selected'


def read_manifest(path, expected_splits):
    contents = path.read_bytes()
    rows = json.loads(contents)
    patients = [str(row['patient_id']).removesuffix('.0') for row in rows]
    if any(not patient for patient in patients) or len(set(patients)) != len(rows):
        raise ValueError(f'{path}: expected one record per patient')
    if {row['split'] for row in rows} != set(expected_splits):
        raise ValueError(f'{path}: expected splits {expected_splits}')
    for split in expected_splits:
        labels = {row['label'] for row in rows if row['split'] == split}
        if labels != set(range(len(LABELS))):
            raise ValueError(f'{path}: split {split} must contain all four labels')
    return rows, set(patients), hashlib.sha256(contents).hexdigest()


def read_windows(rows, records_root):
    windows = []
    for row in rows:
        relative = Path(row['record_path'])
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError(f'Invalid record path: {relative}')
        signal = np.asarray(_load_ptbxl_record(records_root / relative, 'II'), dtype=np.float32)
        start = (len(signal) - WINDOW_SAMPLES) // 2
        window = signal[start:start + WINDOW_SAMPLES]
        if len(window) != WINDOW_SAMPLES or not np.isfinite(window).all() or np.ptp(window) < 1e-6:
            raise ValueError(f'Record {row["record_id"]} has no valid 10-second window')
        windows.append(window)
    return np.stack(windows)


def readout_scores(embedding, params):
    standardized = embedding.copy()
    standardized -= params['mean']
    standardized /= params['scale']
    return standardized @ params['coef'].T + params['intercept'] + params['class_bias']


def metrics(labels, scores):
    result = score(labels, scores)
    labels_in_order = range(len(LABELS))
    predictions = scores.argmax(axis=1)
    precision, recall, _, support = precision_recall_fscore_support(
        labels, predictions, labels=labels_in_order, zero_division=0,
    )
    result['per_class'] = {
        label: {'precision': float(precision[i]), 'recall': float(recall[i]),
                'f1': result['f1'][label], 'support': int(support[i])}
        for i, label in enumerate(LABELS)
    }
    result['confusion_matrix'] = confusion_matrix(labels, predictions, labels=labels_in_order).tolist()
    return result


def tune(embedding, labels, is_train, original):
    validation = embedding[~is_train]
    truth = labels[~is_train]
    baseline = metrics(truth, readout_scores(validation, original))
    trials = []
    best = None
    best_key = None

    def consider(axis, value, params):
        nonlocal best, best_key
        result = metrics(truth, readout_scores(validation, params))
        eligible = (result['f1']['avb'] > baseline['f1']['avb']
                    and result['f1']['afib'] >= baseline['f1']['afib']
                    and result['macro_f1'] >= baseline['macro_f1'] - 0.01)
        trial = {'axis': axis, 'value': value, 'eligible': eligible,
                 'avb_f1': result['f1']['avb'], 'afib_f1': result['f1']['afib'],
                 'macro_f1': result['macro_f1']}
        trials.append(trial)
        key = (trial['avb_f1'], trial['macro_f1'], trial['afib_f1'])
        if eligible and (best_key is None or key > best_key):
            best, best_key = (trial, params), key

    for adjustment in (-1.0, -0.75, -0.5, -0.25, 0.25, 0.5, 0.75, 1.0):
        bias = original['class_bias'].copy()
        bias[AVB] += adjustment
        consider('avb_bias_delta', adjustment, {**original, 'class_bias': bias})

    scaler = StandardScaler()
    training = scaler.fit_transform(embedding[is_train])
    for strength in (0.01, 0.03, 0.3, 1.0, 10.0):
        regression = LogisticRegression(C=strength, max_iter=2000).fit(training, labels[is_train])
        consider('logistic_C', strength, {
            **original, 'mean': scaler.mean_, 'scale': scaler.scale_,
            'coef': regression.coef_, 'intercept': regression.intercept_,
        })
    selected, params = best if best else (None, original)
    return {
        'selected': selected,
        'decision': 'changed' if best else 'retained_b',
        'policy': 'Improve AVB F1, preserve AFIB F1, allow up to 0.01 Macro-F1 loss on validation.',
        'trials': trials,
    }, params


def evaluate(embedding, logits, variants, labels):
    scores = {NATIVE: logits, **{name: readout_scores(embedding, params) for name, params in variants.items()}}
    return {name: metrics(labels, values) for name, values in scores.items()}, scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path, help='Frozen PTB-XL train and validation manifest')
    parser.add_argument('--records-root', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path, help='New directory for the experiment')
    parser.add_argument('--development-features', type=Path, help='Existing hash-named feature cache')
    parser.add_argument('--holdout-manifest', type=Path, help='Additional patient-disjoint test split')
    parser.add_argument('--holdout-root', type=Path)
    parser.add_argument('--code-ecg', type=Path)
    parser.add_argument('--code-labels', type=Path)
    parser.add_argument('--threads', type=int, default=1)
    parser.add_argument('--timing-runs', type=int, default=50)
    parser.add_argument('--onnx', action='store_true', help='Export B and compare CPU backends')
    args = parser.parse_args()
    if bool(args.holdout_manifest) != bool(args.holdout_root):
        parser.error('Pass both holdout arguments together.')
    if bool(args.code_ecg) != bool(args.code_labels):
        parser.error('Pass both CODE-test arguments together.')
    if args.timing_runs < 10 or args.threads < 1 or args.output_dir.exists():
        parser.error('Use at least 10 timing runs, at least one thread, and a new output directory.')

    rows, patients, manifest_hash = read_manifest(args.manifest, ('train', 'validation'))
    if manifest_hash != FROZEN_DEVELOPMENT_SHA256:
        parser.error('Use the original B development manifest to isolate regularization changes.')
    frozen = _load_assets()
    is_train = np.array([row['split'] == 'train' for row in rows])
    labels = np.array([row['label'] for row in rows])
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    if args.development_features:
        if args.development_features.name != f'ptbxl_features_{manifest_hash[:16]}.npz':
            parser.error('Development cache name must match the manifest SHA-256.')
        with np.load(args.development_features, allow_pickle=False) as cached:
            embedding, logits = cached['embedding'], cached['logits']
        if (embedding.shape != (len(rows), frozen['coef'].shape[1])
                or logits.shape != (len(rows), len(LABELS))
                or not np.isfinite(embedding).all() or not np.isfinite(logits).all()):
            parser.error('Development cache dimensions or values are invalid.')
    else:
        embedding, logits = features(read_windows(rows, args.records_root))

    search, tuned = tune(embedding, labels, is_train, frozen)
    variants = {LINEAR_ONLY: {**frozen, 'class_bias': np.zeros(len(LABELS))},
                CURRENT: frozen, TUNED: tuned}
    validation_report, validation_scores = evaluate(embedding[~is_train], logits[~is_train], variants, labels[~is_train])
    print('Validation selection:', search['decision'], search['selected'], flush=True)
    report = {
        'labels': LABELS, 'sample_rate_hz': SAMPLE_RATE, 'window_seconds': WINDOW_SECONDS,
        'development_manifest_sha256': manifest_hash, 'train_patients': int(is_train.sum()),
        'codec_sha256': CODEC_SHA256, 'readout_sha256': READOUT_SHA256,
        'codec_file_bytes': _codec_path().stat().st_size,
        'added_readout': {'parameters': int(frozen['coef'].size + frozen['intercept'].size),
                          'class_offsets': int(frozen['class_bias'].size),
                          'file_bytes': READOUT_PATH.stat().st_size},
        'b_historical_logistic_C': 0.1,
        'selection': search,
        'validation': validation_report,
    }
    predictions = {f'validation_{name}': values for name, values in validation_scores.items()}
    predictions['validation_labels'] = labels[~is_train]
    predictions['validation_record_ids'] = np.array([str(row['record_id']) for row in rows if row['split'] == 'validation'])
    timing_windows = None
    if args.holdout_manifest:
        held_out, held_out_patients, holdout_hash = read_manifest(args.holdout_manifest, ('test',))
        if patients & held_out_patients:
            parser.error('Holdout and development patients overlap.')
        timing_windows = read_windows(held_out, args.holdout_root)
        truth = np.array([row['label'] for row in held_out])
        holdout_report, holdout_scores = evaluate(*features(timing_windows), variants, truth)
        report['patient_disjoint_holdout'] = {'manifest_sha256': holdout_hash, 'metrics': holdout_report}
        predictions.update({f'holdout_{name}': values for name, values in holdout_scores.items()})
        predictions['holdout_labels'] = truth
        predictions['holdout_record_ids'] = np.array([str(row['record_id']) for row in held_out])
        print('Holdout records:', len(held_out), flush=True)
    if args.code_ecg:
        windows, truth, indices = code_test(args.code_ecg, args.code_labels)
        code_report, code_scores = evaluate(*features(windows), variants, truth)
        report['historical_code_test'] = code_report
        predictions.update({f'code_{name}': values for name, values in code_scores.items()})
        predictions['code_labels'] = truth
        predictions['code_row_indices'] = np.array(indices)
        if timing_windows is None:
            timing_windows = windows
        print('Historical CODE-test records:', len(windows), flush=True)
    if timing_windows is None:
        timing_windows = read_windows([row for row in rows if row['split'] == 'validation'], args.records_root)
    report['timing'], onnx_model = benchmark(
        timing_windows, {NATIVE: None, CURRENT: frozen, TUNED: tuned},
        current=CURRENT, runs=args.timing_runs, threads=args.threads, use_onnx=args.onnx,
    )

    args.output_dir.mkdir(parents=True)
    if onnx_model is not None:
        (args.output_dir / 'b_current.onnx').write_bytes(onnx_model)
    np.savez_compressed(args.output_dir / 'c_selected.npz', **tuned)
    np.savez_compressed(args.output_dir / 'predictions.npz', **predictions)
    (args.output_dir / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('Report:', args.output_dir / 'report.json', flush=True)


if __name__ == '__main__':
    main()
