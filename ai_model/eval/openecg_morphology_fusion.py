"""Phase-six development and held-out evaluation of single-lead feature fusion."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import torch
from torch.nn import functional as F

from ai_model.eval.openecg_crosslead_distill import predict_cached, write_json, TEMPERATURE
from ai_model.eval.openecg_distill_features import paired_waveforms
from ai_model.eval.openecg_domain_distill import DOMAINS, domain_metrics, macro_rank
from ai_model.eval.openecg_fourclass_experiment import metrics, read_manifest, readout_scores
from ai_model.eval.openecg_retune_avb import paired_interval
from ai_model.inference.openecg_distilled import DistilledReadout
from ai_model.inference.openecg_fourclass import _load_assets
from ai_model.inference.openecg_morphology import (
    FEATURE_NAMES, INTERVAL_FEATURES, MorphologyReadout, extract_window_features,
)


ROOT = Path('runtime/openecg_training')
PHASE5 = ROOT / 'phase5_domain'
PHASE6 = ROOT / 'phase6_morphology'
PHASE5_CHECKPOINT = PHASE5 / 'training/balanced_distill.pt'
SEED = 20261218
DEVELOPMENT = (
    (ROOT / 'ptbxl_manifest.json', Path('runtime/ptbxl_eval')),
    (ROOT / 'phase2_avb/georgia/manifest.json', None),
    (ROOT / 'phase3_afib/chapman/manifest.json', None),
)
PRIOR_EXTERNAL = (
    PHASE5 / 'georgia/manifest.json',
    PHASE5 / 'chapman/manifest.json',
)
FRESH_EXTERNAL = (
    PHASE6 / 'georgia/manifest.json',
    PHASE6 / 'chapman/manifest.json',
)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def prepare_development():
    output = PHASE6 / 'development'
    if (output / 'features.npz').exists():
        raise FileExistsError(output / 'features.npz')
    old_split_path = PHASE5 / 'development/split.json'
    old_split = json.loads(old_split_path.read_text())
    parts, labels, train, domains, record_ids = [], [], [], [], []
    for domain, (manifest, records_root) in enumerate(DEVELOPMENT):
        if not domain:
            rows, _, fingerprint = read_manifest(manifest, ('train', 'validation'))
            if fingerprint != old_split['ptbxl_development_manifest_sha256']:
                raise ValueError('Changed PTB-XL development split.')
            splits = [row['split'] for row in rows]
        else:
            stored = old_split['historical_domains'][DOMAINS[domain]]
            rows = json.loads(manifest.read_text())['records']
            if digest(manifest) != stored['manifest_sha256']:
                raise ValueError('Changed external development manifest.')
            if [(row['record_id'], row['label']) for row in rows] != [
                (row['record_id'], row['label']) for row in stored['records']
            ]:
                raise ValueError('External development order mismatch.')
            splits = [row['split'] for row in stored['records']]
        signals = paired_waveforms(rows, records_root or manifest.parent / 'records', all_leads=False)
        for start in range(0, len(signals), 60):
            parts.append(extract_window_features(signals[start:start + 60]))
            print(DOMAINS[domain], min(start + 60, len(signals)), '/', len(signals), flush=True)
        labels.extend(row['label'] for row in rows)
        train.extend(split == 'train' for split in splits)
        domains.extend([domain] * len(rows))
        record_ids.extend(str(row['record_id']) for row in rows)
    embedding, statistics, morphology = (np.concatenate(values) for values in zip(*parts, strict=True))
    labels, train, domains = np.array(labels), np.array(train), np.array(domains)
    with np.load(PHASE5 / 'development/features.npz', allow_pickle=False) as previous:
        for name, values in (('labels', labels), ('train', train), ('domains', domains)):
            if not np.array_equal(previous[name], values):
                raise ValueError(f'Phase-five development alignment mismatch: {name}')
        # Verify fresh signal extraction against the archived phase-five cache.
        for name, values in (('embedding', embedding), ('statistics', statistics)):
            if not np.allclose(previous[name], values, atol=2e-4, rtol=1e-4):
                raise ValueError(f'Phase-five feature reproduction mismatch: {name}')
        teacher = previous['teacher'].copy()
    output.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(output / 'features.npz', embedding=embedding, statistics=statistics,
                        morphology=morphology, labels=labels, train=train, domains=domains,
                        teacher=teacher, record_ids=np.array(record_ids))
    write_json(output / 'split.json', {
        'phase5_split_sha256': digest(old_split_path),
        'phase5_feature_sha256': digest(PHASE5 / 'development/features.npz'),
        'manifests_sha256': {DOMAINS[i]: digest(path) for i, (path, _) in enumerate(DEVELOPMENT)},
        'feature_names': FEATURE_NAMES,
    })


def scores(model, features):
    model.eval()
    with torch.inference_mode():
        return model(*[torch.from_numpy(array) for array in features]).numpy()


def fit_variant(name, feature_count, morphology_only, bbb_weight, features, labels, train, domains,
                target, epochs, output):
    torch.manual_seed(SEED)
    rng = np.random.default_rng(SEED)
    model = MorphologyReadout(DistilledReadout.load_checkpoint(PHASE5_CHECKPOINT),
                              feature_count, morphology_only)
    tensors = tuple(torch.from_numpy(array) for array in features)
    model.set_scaler(tensors[-1][train])
    truth = torch.from_numpy(labels.astype(np.int64))
    soft = torch.from_numpy(target)
    weight = torch.tensor([1.0, 1.0, 1.0, bbb_weight])
    optimizer = torch.optim.AdamW(
        [parameter for parameter in model.parameters() if parameter.requires_grad],
        lr=1e-3, weight_decay=1e-3,
    )
    groups = [np.flatnonzero(train & (domains == domain)) for domain in range(len(DOMAINS))]
    val_features = tuple(array[~train] for array in features)
    best, best_state, history = None, None, []
    for epoch in range(1, epochs + 1):
        model.train()
        losses = []
        for _ in range(int(np.ceil(train.sum() / 36))):
            idx = rng.permutation(np.concatenate([rng.choice(group, 12, replace=True) for group in groups]))
            prediction = model(*[array[idx] for array in tensors])
            ce = F.cross_entropy(prediction, truth[idx], weight=weight)
            kd = F.kl_div(F.log_softmax(prediction / TEMPERATURE, dim=1),
                          F.softmax(soft[idx] / TEMPERATURE, dim=1), reduction='batchmean') * TEMPERATURE ** 2
            loss = 0.75 * ce + 0.25 * kd
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
            losses.append(float(loss.item()))
        if not np.isfinite(losses).all():
            raise ValueError(f'Non-finite loss for {name}.')
        validation = domain_metrics(labels[~train], scores(model, val_features), domains[~train])
        rank = (*macro_rank(validation), float(np.mean([item['f1']['bbb'] for item in validation.values()])))
        history.append({'epoch': epoch, 'loss': float(np.mean(losses)), 'validation': validation})
        if best is None or rank > best[0]:
            best = rank, epoch, validation
            best_state = deepcopy(model.state_dict())
    model.load_state_dict(best_state)
    checkpoint = output / f'{name}.pt'
    model.save_checkpoint(checkpoint)
    rank, epoch, validation = best
    print(name, 'epoch', epoch, 'validation mean Macro-F1:', rank[0], 'BBB F1:', rank[2], flush=True)
    return {
        'features': feature_count, 'morphology_only': morphology_only, 'bbb_weight': bbb_weight,
        'best_epoch': epoch, 'validation': validation, 'rank': rank, 'history': history,
        'trainable_parameters': sum(p.numel() for p in model.parameters() if p.requires_grad),
        'checkpoint_sha256': digest(checkpoint),
    }


def train_variants(epochs):
    source = PHASE6 / 'development/features.npz'
    output = PHASE6 / 'training'
    if output.exists():
        raise FileExistsError(output)
    with np.load(source, allow_pickle=False) as cache:
        features = tuple(cache[key] for key in ('embedding', 'statistics', 'morphology'))
        labels, train, domains, teacher = (cache[key] for key in ('labels', 'train', 'domains', 'teacher'))
    if features[-1].shape != (len(labels), len(FEATURE_NAMES)) or not all(
        np.isfinite(array).all() for array in features
    ):
        raise ValueError('Invalid development feature cache.')
    phase5_report = json.loads((PHASE5 / 'training/training_report.json').read_text())
    if digest(PHASE5_CHECKPOINT) != phase5_report['variants']['balanced_distill']['checkpoint_sha256']:
        raise ValueError('Phase-five checkpoint changed.')
    teacher_file = PHASE5 / 'training/teacher_readout.npz'
    with np.load(teacher_file, allow_pickle=False) as original_teacher:
        standardized = (teacher - original_teacher['mean']) / original_teacher['scale']
        target = (standardized @ original_teacher['coef'].T + original_teacher['intercept']).astype(np.float32)
    baseline = predict_cached(DistilledReadout.load_checkpoint(PHASE5_CHECKPOINT),
                              features[0][~train], features[1][~train])
    previous = domain_metrics(labels[~train], baseline, domains[~train])
    output.mkdir(parents=True)
    variants = {
        name: fit_variant(name, count, only, weight, features, labels, train, domains, target, epochs, output)
        for name, count, only, weight in (
            ('morphology_only', len(FEATURE_NAMES), True, 1.0),
            ('interval_fusion', len(INTERVAL_FEATURES), False, 1.0),
            ('waveform_fusion', len(FEATURE_NAMES), False, 1.0),
            ('bbb_weighted_fusion', len(FEATURE_NAMES), False, 1.4),
        )
    }
    selected = max((key for key in variants if not variants[key]['morphology_only']),
                   key=lambda key: variants[key]['rank'])
    report = {
        'protocol': 'single_lead_morphology_residual_v1', 'seed': SEED,
        'phase5_sha256': digest(PHASE5_CHECKPOINT), 'teacher_sha256': digest(teacher_file),
        'development_features_sha256': digest(source),
        'development_split_sha256': digest(source.parent / 'split.json'),
        'selection': 'Highest equal-domain validation Macro-F1; ties: worst-domain Macro-F1, mean BBB F1.',
        'selected': selected, 'phase5_validation': previous, 'phase5_rank': macro_rank(previous),
        'variants': variants,
        'hyperparameters': {'epochs': epochs, 'lr': 0.001, 'weight_decay': 0.001,
                            'batch_size': 36, 'per_domain': 12, 'dropout': 0.2,
                            'kd_weight': 0.25, 'temperature': TEMPERATURE},
    }
    write_json(output / 'training_report.json', report)
    print('Locked candidate:', selected, 'phase5 validation:', macro_rank(previous), flush=True)


def check_external(manifest, domain, fresh):
    data = json.loads(manifest.read_text())
    rows = data['records']
    if data['source']['dataset'] != DOMAINS[domain] or data['partition'] != 'unseen_external_test':
        raise ValueError(f'Unexpected external manifest: {manifest}')
    ids = {row['record_id'] for row in rows}
    excluded = {row['record_id'] for row in json.loads(DEVELOPMENT[domain][0].read_text())['records']}
    if fresh:
        excluded.update(row['record_id'] for row in json.loads(PRIOR_EXTERNAL[domain - 1].read_text())['records'])
    if len(ids) != len(rows) or ids & excluded or set(row['label'] for row in rows) != {0, 1, 2, 3}:
        raise ValueError('External cohort overlaps development or lacks classes.')
    return rows


def benchmark(signals, baseline, candidate):
    # Same warmed CPU, same single-lead windows, one window per call.
    timings = {}
    for name, model in (('phase5', baseline), ('phase6', candidate)):
        model.score_windows(signals[:1])
        samples = []
        for signal in signals[:12]:
            start = perf_counter()
            model.score_windows(signal[None])
            samples.append((perf_counter() - start) * 1000)
        timings[name] = {'median_ms': float(np.median(samples)), 'mean_ms': float(np.mean(samples)),
                         'p95_ms': float(np.percentile(samples, 95)), 'windows': len(samples)}
    return timings


def verify(fresh):
    result_name = 'fresh_results' if fresh else 'historical_results'
    output = PHASE6 / result_name
    if output.exists():
        raise FileExistsError(output)
    training_file = PHASE6 / 'training/training_report.json'
    report = json.loads(training_file.read_text())
    if report['phase5_sha256'] != digest(PHASE5_CHECKPOINT):
        raise ValueError('Phase-five checkpoint changed after selection.')
    candidates = {}
    for name, variant in report['variants'].items():
        path = training_file.parent / f'{name}.pt'
        if digest(path) != variant['checkpoint_sha256']:
            raise ValueError(f'Changed locked candidate: {name}')
        candidates[name] = MorphologyReadout.load_checkpoint(path)
    locked = report['selected']
    phase5 = DistilledReadout.load_checkpoint(PHASE5_CHECKPOINT)
    external = FRESH_EXTERNAL if fresh else PRIOR_EXTERNAL
    results, pooled_labels, pooled_scores, predictions = {}, [], {}, {}
    timing = None
    for domain, manifest in enumerate(external, 1):
        rows = check_external(manifest, domain, fresh)
        labels = np.array([row['label'] for row in rows])
        signals = paired_waveforms(rows, manifest.parent / 'records', all_leads=False)
        features = extract_window_features(signals)
        all_scores = {
            'b_deployed': readout_scores(features[0], _load_assets()),
            'phase5': predict_cached(phase5, features[0], features[1]),
        }
        all_scores.update({candidate: scores(model, features) for candidate, model in candidates.items()})
        indices = np.linspace(0, len(labels) - 1, 12, dtype=int)
        actual = candidates[locked].score_windows(signals[indices])
        maximum = float(np.abs(actual - all_scores[locked][indices]).max())
        if not np.array_equal(actual.argmax(1), all_scores[locked][indices].argmax(1)) or maximum > 2e-4:
            raise ValueError(f'Waveform inference parity failed: {maximum}')
        domain_name = DOMAINS[domain]
        results[domain_name] = {
            'manifest_sha256': digest(manifest), 'records': len(rows),
            'metrics': {key: metrics(labels, value) for key, value in all_scores.items()},
            'delta_vs_phase5_95pct': paired_interval(labels, all_scores['phase5'], all_scores[locked]),
            'waveform_parity': {'records': len(indices), 'max_logit_delta': maximum, 'classes_equal': True},
        }
        pooled_labels.append(labels)
        predictions[f'{domain_name}_labels'] = labels
        predictions[f'{domain_name}_record_ids'] = np.array([row['record_id'] for row in rows])
        for key, value in all_scores.items():
            pooled_scores.setdefault(key, []).append(value)
            predictions[f'{domain_name}_{key}'] = value
        if timing is None:
            timing = benchmark(signals[indices], phase5, candidates[locked])
        print(domain_name, {key: round(value['macro_f1'], 4)
                            for key, value in results[domain_name]['metrics'].items()}, flush=True)
    labels = np.concatenate(pooled_labels)
    pooled = {key: np.concatenate(values) for key, values in pooled_scores.items()}
    pooled_metrics = {key: metrics(labels, value) for key, value in pooled.items()}
    interval = paired_interval(labels, pooled['phase5'], pooled[locked])
    stage5 = pooled_metrics['phase5']
    candidate = pooled_metrics[locked]
    passes = interval[0] > 0 and candidate['per_class']['bbb']['recall'] > stage5['per_class']['bbb']['recall']
    passes = passes and all(item['metrics'][locked]['macro_f1'] >= item['metrics']['phase5']['macro_f1']
                             for item in results.values())
    result = {
        'protocol': report['protocol'], 'training_report_sha256': digest(training_file),
        'selected': locked, 'fresh_external_records': fresh, 'by_domain': results,
        'pooled_metrics': pooled_metrics, 'delta_vs_phase5_95pct': interval,
        'mean_domain_macro_f1': {key: float(np.mean([item['metrics'][key]['macro_f1']
                                                   for item in results.values()])) for key in pooled},
        'cpu_timing': timing, 'threads': torch.get_num_threads(),
        'decision': ('verified_candidate' if passes else 'retain_phase5') if fresh else 'historical_only',
    }
    output.mkdir(parents=True)
    np.savez_compressed(output / 'predictions.npz', **predictions)
    write_json(output / 'report.json', result)
    print('Pooled Macro-F1:', {key: value['macro_f1'] for key, value in pooled_metrics.items()},
          'interval:', interval, 'decision:', result['decision'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('cache', 'train', 'historical', 'fresh'))
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--epochs', type=int, default=30)
    args = parser.parse_args()
    if args.threads < 1 or args.epochs < 1:
        parser.error('Threads and epochs must be positive.')
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    if args.mode == 'cache':
        prepare_development()
    elif args.mode == 'train':
        train_variants(args.epochs)
    else:
        verify(args.mode == 'fresh')


if __name__ == '__main__':
    main()
