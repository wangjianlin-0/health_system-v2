"""Lock a second-phase AVB score adjustment, then check fresh public ECG records."""
import argparse
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

import numpy as np
import torch
from scipy.special import logsumexp
from sklearn.metrics import f1_score

from ai_model.eval.openecg_fourclass_experiment import metrics, read_windows, readout_scores
from ai_model.inference.openecg_features import LABELS, features
from ai_model.inference.openecg_fourclass import CODEC_SHA256, READOUT_SHA256, _load_assets


AVB = LABELS.index('avb')
AFIB = LABELS.index('afib')
OTHER_CLASSES = [index for index in range(len(LABELS)) if index != AVB]
PROTOCOL = 'avb_native_evidence_adjustment_v1'


def native_margin(native_scores):
    return native_scores[:, AVB] - logsumexp(native_scores[:, OTHER_CLASSES], axis=1)


def adjusted_scores(base_scores, native_scores, parameters):
    evidence = (native_margin(native_scores) - parameters['median']) / parameters['iqr']
    scores = base_scores.copy()
    scores[:, AVB] += parameters['bias'] + parameters['weight'] * np.clip(evidence, -2, 2)
    return scores


def class_f1(labels, scores):
    return f1_score(labels, scores.argmax(axis=1), labels=range(len(LABELS)), average=None, zero_division=0)


def write_new(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2)
        stream.write('\n')


def select(predictions_path, output_path):
    # Phase 1's fold10 remains historical. These two seen cohorts are development only.
    names = ('ptbxl_fold9', 'historical_code_test')
    with np.load(predictions_path, allow_pickle=False) as saved:
        cohorts = {
            name: (saved[f'{prefix}_labels'], saved[f'{prefix}_b_current'], saved[f'{prefix}_a_native'])
            for name, prefix in zip(names, ('validation', 'code'), strict=True)
        }
    pooled = np.concatenate([native_margin(native) for _, _, native in cohorts.values()])
    q25, median, q75 = np.percentile(pooled, [25, 50, 75])
    if q75 <= q25:
        raise ValueError('Native AVB margin has no usable spread.')
    baseline = np.stack([class_f1(y, base) for y, base, _ in cohorts.values()])
    trials = []
    eligible = []
    for weight, bias in product((0, 0.125, 0.25, 0.5, 0.75, 1, 1.5, 2),
                                (-1, -0.75, -0.5, -0.25, 0, 0.25, 0.5, 0.75, 1)):
        parameters = {'weight': weight, 'bias': bias, 'median': float(median), 'iqr': float(q75 - q25)}
        result = np.stack([class_f1(y, adjusted_scores(base, native, parameters))
                           for y, base, native in cohorts.values()])
        differences = result - baseline
        qualifies = bool(np.all(differences[:, AVB] > 0)
                         and np.all(differences[:, AFIB] >= 0)
                         and np.all(differences.mean(axis=1) >= 0))
        trial = {
            'parameters': parameters, 'eligible': qualifies,
            'by_cohort': {
                name: {'macro_f1': float(row.mean()), 'avb_f1': float(row[AVB]),
                       'afib_f1': float(row[AFIB])}
                for name, row in zip(names, result, strict=True)
            },
        }
        trials.append(trial)
        if qualifies:
            key = (float(differences[:, AVB].min()), float(differences.mean()), -weight, -abs(bias))
            eligible.append((key, trial))
    selected = max(eligible, key=lambda entry: entry[0])[1] if eligible else None
    lock = {
        'protocol': PROTOCOL, 'label_order': LABELS,
        'codec_sha256': CODEC_SHA256, 'b_readout_sha256': READOUT_SHA256,
        'development_predictions_sha256': sha256(predictions_path.read_bytes()).hexdigest(),
        'development_baseline': {name: metrics(y, base) for name, (y, base, _) in cohorts.items()},
        'selection_rule': 'Improve AVB F1 and preserve AFIB F1 and Macro-F1 in both development cohorts. '
                          'Rank by minimum AVB F1 gain, then average Macro-F1 gain, then smaller adjustment.',
        'trials': trials, 'selected': selected,
    }
    write_new(output_path, lock)
    print(json.dumps({'eligible_trials': len(eligible), 'selected': selected}, indent=2), flush=True)


def macro_f1_from_matrices(matrices):
    true_positives = np.diagonal(matrices, axis1=-2, axis2=-1)
    denominator = matrices.sum(axis=-1) + matrices.sum(axis=-2)
    return np.divide(2 * true_positives, denominator, out=np.zeros_like(denominator, dtype=float),
                     where=denominator > 0).mean(axis=-1)


def paired_interval(labels, baseline, candidate):
    generator = np.random.default_rng(20261129)
    groups = [np.flatnonzero(labels == label) for label in range(len(LABELS))]
    bootstrap = np.concatenate([generator.choice(group, size=(2000, len(group)), replace=True)
                                for group in groups], axis=1)
    indices = np.arange(len(LABELS))
    true = labels[bootstrap, None, None] == indices[None, None, :, None]

    def scores(predictions):
        predicted = predictions.argmax(axis=1)[bootstrap]
        predicted = predicted[..., None, None] == indices[None, None, None, :]
        counts = (true & predicted).sum(axis=1)
        return macro_f1_from_matrices(counts)

    return np.percentile(scores(candidate) - scores(baseline), [2.5, 97.5]).tolist()


def external_scores(manifest_path, records_root, threads, expected_dataset=None):
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    if expected_dataset is not None and manifest['source']['dataset'] != expected_dataset:
        raise ValueError(f'Expected external dataset {expected_dataset}.')
    rows = manifest['records']
    if manifest['partition'] != 'unseen_external_test' or len({row['record_id'] for row in rows}) != len(rows):
        raise ValueError('Expected fresh external records with unique record IDs.')
    labels = np.array([row['label'] for row in rows])
    if set(labels) != set(range(len(LABELS))):
        raise ValueError('External set must contain all four target classes.')
    for row in rows:
        record = Path(row['record_path'])
        if record.name != row['record_id'] or len(record.parts) != 1:
            raise ValueError(f'Unexpected external record path: {record}')
        for extension, field in (('.hea', 'header_sha256'), ('.mat', 'signal_sha256')):
            file = records_root / record.with_suffix(extension)
            if sha256(file.read_bytes()).hexdigest() != row[field]:
                raise ValueError(f'External file hash differs from the frozen manifest: {file}')

    torch.set_num_threads(threads)
    torch.set_num_interop_threads(1)
    embedding, native = features(read_windows(rows, records_root))
    baseline_scores = readout_scores(embedding, _load_assets())
    return manifest, sha256(manifest_bytes).hexdigest(), labels, native, baseline_scores


def verify(lock_path, manifest_path, records_root, output_dir, threads):
    lock_bytes = lock_path.read_bytes()
    lock = json.loads(lock_bytes)
    if (lock['protocol'] != PROTOCOL or lock['b_readout_sha256'] != READOUT_SHA256
            or lock['codec_sha256'] != CODEC_SHA256 or lock['selected'] is None):
        raise ValueError('Expected a locked eligible candidate for the frozen B variant.')
    manifest, manifest_hash, labels, native, baseline_scores = external_scores(manifest_path, records_root, threads)
    candidate_scores = adjusted_scores(baseline_scores, native, lock['selected']['parameters'])
    baseline, candidate = metrics(labels, baseline_scores), metrics(labels, candidate_scores)
    interval = paired_interval(labels, baseline_scores, candidate_scores)
    gains = {key: candidate['f1'][key] - baseline['f1'][key] for key in ('avb', 'afib')}
    gains['macro_f1'] = candidate['macro_f1'] - baseline['macro_f1']
    approved = bool(interval[0] > 0 and gains['avb'] > 0 and gains['afib'] >= 0)
    report = {
        'protocol': PROTOCOL, 'label_order': LABELS, 'cohort': manifest['source'],
        'candidate_lock_sha256': sha256(lock_bytes).hexdigest(),
        'test_manifest_sha256': manifest_hash,
        'candidate': lock['selected'],
        'baseline_metrics': baseline, 'candidate_metrics': candidate,
        'delta': gains, 'macro_f1_delta_bootstrap_95pct': interval,
        'bootstrap_unit': 'record, stratified by class, paired; source does not expose patient identifiers',
        'decision_rule': 'Require a positive lower bound for Macro-F1 gain, higher AVB F1, and no AFIB F1 drop.',
        'decision': 'verified_candidate' if approved else 'keep_current_b',
    }
    output_dir.mkdir(parents=True, exist_ok=False)
    np.savez_compressed(output_dir / 'test_predictions.npz', labels=labels, baseline_scores=baseline_scores,
                        candidate_scores=candidate_scores,
                        record_ids=np.array([row['record_id'] for row in manifest['records']]))
    write_new(output_dir / 'report.json', report)
    print(json.dumps({'decision': report['decision'], 'delta': gains, 'interval': interval}, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    tune = commands.add_parser('select')
    tune.add_argument('--phase1-predictions', type=Path, required=True)
    tune.add_argument('--lock-output', type=Path, required=True)
    test = commands.add_parser('verify')
    test.add_argument('--lock', type=Path, required=True)
    test.add_argument('--manifest', type=Path, required=True)
    test.add_argument('--records-root', type=Path, required=True)
    test.add_argument('--output-dir', type=Path, required=True)
    test.add_argument('--threads', type=int, default=2)
    args = parser.parse_args()
    if args.command == 'select':
        select(args.phase1_predictions, args.lock_output)
    else:
        if args.threads < 1 or args.output_dir.exists():
            parser.error('Use at least one thread and a new output directory.')
        verify(args.lock, args.manifest, args.records_root, args.output_dir, args.threads)


if __name__ == '__main__':
    main()
