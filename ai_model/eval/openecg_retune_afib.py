"""Lock an AFIB/AVB disagreement rule and compare it on a fresh external sample."""
import argparse
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

import numpy as np
from sklearn.metrics import precision_recall_fscore_support

from ai_model.eval.openecg_fourclass_experiment import metrics
from ai_model.eval.openecg_retune_avb import (
    AFIB, AVB, PROTOCOL as AVB_PROTOCOL, adjusted_scores, external_scores, paired_interval, write_new,
)
from ai_model.inference.openecg_features import LABELS
from ai_model.inference.openecg_fourclass import CODEC_SHA256, READOUT_SHA256


PROTOCOL = 'afib_avb_disagreement_review_v1'
NON_AFIB = [i for i in range(len(LABELS)) if i != AFIB]
METRICS = ('afib_recall', 'afib_precision', 'afib_f1', 'avb_f1', 'macro_f1')


def review_avb(base_scores, native, parameters):
    native_gap = native[:, AFIB] - native[:, NON_AFIB].max(axis=1)
    baseline_gap = base_scores[:, AVB] - base_scores[:, AFIB]
    correction = (
        (base_scores.argmax(axis=1) == AVB)
        & (native_gap >= parameters['min_native_afib_margin'])
        & (baseline_gap <= parameters['max_b_avb_margin'])
    )
    scores = base_scores.copy()
    scores[correction, AFIB] = np.nextafter(scores[correction, AVB], np.inf)
    return scores


def compact_metrics(labels, scores):
    precision, recall, f1, _ = precision_recall_fscore_support(
        labels, scores.argmax(axis=1), labels=range(len(LABELS)), zero_division=0,
    )
    return np.array([recall[AFIB], precision[AFIB], f1[AFIB], f1[AVB], f1.mean()])


def select(phase1_path, georgia_path, output_path):
    with np.load(phase1_path, allow_pickle=False) as phase1, np.load(georgia_path, allow_pickle=False) as georgia:
        cohorts = {
            'ptbxl_fold9': (phase1['validation_labels'], phase1['validation_b_current'], phase1['validation_a_native']),
            'historical_code_test': (phase1['code_labels'], phase1['code_b_current'], phase1['code_a_native']),
            'historical_georgia': (georgia['labels'], georgia['baseline'], georgia['native']),
        }
    baseline = np.stack([compact_metrics(labels, scores) for labels, scores, _ in cohorts.values()])
    trials, eligible = [], []
    native_thresholds = (0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4, 5, 6)
    b_thresholds = (0.25, 0.5, 1, 1.5, 2, 3, 4, 5, 6, 8, 10)
    for native_gap, b_gap in product(native_thresholds, b_thresholds):
        parameters = {'min_native_afib_margin': native_gap, 'max_b_avb_margin': b_gap}
        result = np.stack([compact_metrics(labels, review_avb(scores, native, parameters))
                           for labels, scores, native in cohorts.values()])
        delta = result - baseline
        # Limit development trade-offs separately for each cohort, then favor stable Macro-F1.
        qualifies = bool(delta[-1, 0] > 0 and delta[:, 4].mean() > 0
                         and np.all(delta[:, 1:] >= np.array([-0.05, -0.02, -0.03, -0.01])))
        trial = {
            'parameters': parameters, 'eligible': qualifies,
            'metrics': {name: dict(zip(METRICS, row.tolist(), strict=True))
                        for name, row in zip(cohorts, result, strict=True)},
        }
        trials.append(trial)
        if qualifies:
            rank = (float(delta[:, 4].min()), float(delta[:, 4].mean()), float(delta[-1, 0]), -b_gap, native_gap)
            eligible.append((rank, trial))
    selected = max(eligible, key=lambda item: item[0])[1] if eligible else None
    write_new(output_path, {
        'protocol': PROTOCOL, 'label_order': LABELS, 'codec_sha256': CODEC_SHA256,
        'b_readout_sha256': READOUT_SHA256,
        'development_input_sha256': {'phase1': sha256(phase1_path.read_bytes()).hexdigest(),
                                     'georgia': sha256(georgia_path.read_bytes()).hexdigest()},
        'selection_rule': 'Increase historical Georgia AFIB recall and average Macro-F1. Per-cohort losses '
                          'may not exceed 0.05 AFIB precision, 0.02 AFIB F1, 0.03 AVB F1 and 0.01 Macro-F1.',
        'development_baseline': {name: dict(zip(METRICS, row.tolist(), strict=True))
                                 for name, row in zip(cohorts, baseline, strict=True)},
        'selected': selected, 'trials': trials,
    })
    print(json.dumps({'eligible': len(eligible), 'selected': selected}, indent=2), flush=True)


def verify(lock_path, phase2_path, manifest_path, records_root, output_dir, threads):
    lock_bytes, phase2_bytes = lock_path.read_bytes(), phase2_path.read_bytes()
    lock, phase2 = json.loads(lock_bytes), json.loads(phase2_bytes)
    for candidate, expected_protocol in ((lock, PROTOCOL), (phase2, AVB_PROTOCOL)):
        if (candidate['protocol'] != expected_protocol or candidate['codec_sha256'] != CODEC_SHA256
                or candidate['b_readout_sha256'] != READOUT_SHA256 or candidate['selected'] is None):
            raise ValueError('Candidate lock does not match the frozen codec and readout.')
    manifest, manifest_hash, labels, native, baseline = external_scores(
        manifest_path, records_root, threads, expected_dataset='Chapman-Shaoxing',
    )

    scores = {
        'b_deployed': baseline,
        'phase2_avb': adjusted_scores(baseline, native, phase2['selected']['parameters']),
        'phase3_afib': review_avb(baseline, native, lock['selected']['parameters']),
    }
    evaluated = {name: metrics(labels, outputs) for name, outputs in scores.items()}
    delta = compact_metrics(labels, scores['phase3_afib']) - compact_metrics(labels, baseline)
    interval = paired_interval(labels, baseline, scores['phase3_afib'])
    eligible = bool(interval[0] > 0 and delta[0] > 0 and delta[2] > 0 and delta[3] >= -0.03)
    result = {
        'protocol': PROTOCOL, 'label_order': LABELS, 'cohort': manifest['source'],
        'candidate_lock_sha256': sha256(lock_bytes).hexdigest(), 'phase2_lock_sha256': sha256(phase2_bytes).hexdigest(),
        'test_manifest_sha256': manifest_hash, 'candidate': lock['selected'],
        'metrics': evaluated, 'phase3_delta_vs_b': dict(zip(METRICS, delta.tolist(), strict=True)),
        'macro_f1_delta_bootstrap_95pct': interval,
        'bootstrap_unit': 'paired record, stratified by label; public headers lack patient identifiers',
        'decision_rule': 'Positive lower bound for Macro-F1 gain, higher AFIB recall and F1, and AVB F1 loss at most 0.03.',
        'decision': 'verified_candidate' if eligible else 'keep_current_b',
    }
    output_dir.mkdir(parents=True, exist_ok=False)
    np.savez_compressed(output_dir / 'test_predictions.npz', labels=labels, native_scores=native,
                        record_ids=np.array([row['record_id'] for row in manifest['records']]), **scores)
    write_new(output_dir / 'report.json', result)
    print(json.dumps({'decision': result['decision'], 'delta': result['phase3_delta_vs_b'],
                      'interval': interval}, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_subparsers(dest='mode', required=True)
    development = mode.add_parser('select')
    development.add_argument('--phase1-predictions', type=Path, required=True)
    development.add_argument('--georgia-development', type=Path, required=True)
    development.add_argument('--lock-output', type=Path, required=True)
    evaluation = mode.add_parser('verify')
    for option in ('lock', 'phase2-lock', 'manifest', 'records-root', 'output-dir'):
        evaluation.add_argument(f'--{option}', type=Path, required=True)
    evaluation.add_argument('--threads', type=int, default=2)
    args = parser.parse_args()
    if args.mode == 'select':
        select(args.phase1_predictions, args.georgia_development, args.lock_output)
    else:
        if args.threads < 1 or args.output_dir.exists():
            parser.error('Use at least one thread and a new output directory.')
        verify(args.lock, args.phase2_lock, args.manifest, args.records_root, args.output_dir, args.threads)


if __name__ == '__main__':
    main()
