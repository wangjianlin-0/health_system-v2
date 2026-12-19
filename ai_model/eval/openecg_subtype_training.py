"""Expand development across sources and train four-class/BBB subtype models."""
import argparse
import ast
from copy import deepcopy
import csv
import json
from pathlib import Path
import re
from time import perf_counter

import numpy as np
import torch
from torch.nn import functional as F

from ai_model.eval.openecg_crosslead_distill import predict_cached, write_json, TEMPERATURE
from ai_model.eval.openecg_distill_features import paired_waveforms
from ai_model.eval.openecg_domain_distill import DOMAINS, domain_metrics, macro_rank
from ai_model.eval.openecg_fourclass_experiment import metrics, readout_scores
from ai_model.eval.openecg_morphology_fusion import (
    ROOT, PHASE5, PHASE6, PHASE5_CHECKPOINT, DEVELOPMENT, PRIOR_EXTERNAL, FRESH_EXTERNAL,
    digest, scores as morphology_scores,
)
from ai_model.eval.openecg_retune_avb import paired_interval
from ai_model.inference.openecg_distilled import DistilledReadout
from ai_model.inference.openecg_fourclass import _load_assets
from ai_model.inference.openecg_morphology import (
    FEATURE_NAMES, INTERVAL_FEATURES, MorphologyReadout, extract_window_features,
)
from ai_model.inference.openecg_subtypes import SubtypeReadout


PHASE7 = ROOT / 'phase7_subtypes'
PHASE6_CHECKPOINT = PHASE6 / 'training/interval_fusion.pt'
METADATA = Path('runtime/ptbxl_v2/ptbxl_patient_fold_manifest.csv')
SEED = 20261219
FEATURE_KEYS = ('embedding', 'statistics', 'morphology')
LEFT = {'164909002', '733534002'}
RIGHT = {'59118001', '713427006'}
VARIANTS = (
    ('supervised_control', len(INTERVAL_FEATURES), 0.0, 0.0, False),
    ('interval_multitask', len(INTERVAL_FEATURES), 0.25, 0.0, False),
    ('waveform_multitask', len(FEATURE_NAMES), 0.25, 0.0, False),
    ('waveform_contrastive', len(FEATURE_NAMES), 0.25, 0.08, False),
    ('waveform_hard_contrastive', len(FEATURE_NAMES), 0.25, 0.08, True),
)


def subtype_code(label, codes, left, right):
    if label != 3:
        return 0
    value = int(bool(codes & left)) + 2 * int(bool(codes & right))
    if not value:
        raise ValueError('BBB record lacks supported subtype annotation.')
    return value


def external_subtypes(rows, manifest):
    values = []
    for row in rows:
        record = manifest.parent / 'records' / row['record_path']
        header = record.with_suffix('.hea')
        if digest(header) != row['header_sha256']:
            raise ValueError(f'Changed annotation for {record}')
        match = re.search(r'^#\s*Dx\s*:\s*([^\r\n]+)', header.read_text(), re.MULTILINE)
        if not match:
            raise ValueError(f'Missing diagnostic codes for {record}')
        codes = {code.strip() for code in match.group(1).split(',')}
        values.append(subtype_code(row['label'], codes, LEFT, RIGHT))
    return np.array(values)


def extract_batches(signals):
    chunks = [extract_window_features(signals[start:start + 60]) for start in range(0, len(signals), 60)]
    return tuple(np.concatenate(part) for part in zip(*chunks, strict=True))


def prepare():
    output = PHASE7 / 'development'
    if output.exists():
        raise FileExistsError(output)
    previous_path = PHASE6 / 'development/features.npz'
    with np.load(previous_path, allow_pickle=False) as previous:
        features = [[previous[key]] for key in FEATURE_KEYS]
        labels, train, domains, ids = ([previous[key]] for key in ('labels', 'train', 'domains', 'record_ids'))
    with METADATA.open(encoding='utf-8-sig') as stream:
        metadata = {row['record_id']: set(ast.literal_eval(row['scp_codes'])) for row in csv.DictReader(stream)}
    ptb_rows = json.loads(DEVELOPMENT[0][0].read_text())
    original_rows = ptb_rows[:]
    original_subtypes = [subtype_code(row['label'], metadata[str(row['record_id'])],
                                      {'CLBBB'}, {'CRBBB'}) for row in ptb_rows]
    manifest_hashes = {'ptbxl_metadata': digest(METADATA), 'ptbxl': digest(DEVELOPMENT[0][0])}
    for manifest, _ in DEVELOPMENT[1:]:
        rows = json.loads(manifest.read_text())['records']
        original_rows.extend(rows)
        original_subtypes.extend(external_subtypes(rows, manifest))
        manifest_hashes[str(manifest)] = digest(manifest)
    if not np.array_equal(ids[0], [str(row['record_id']) for row in original_rows]):
        raise ValueError('Archived phase-six record order differs from subtype labels.')
    if not np.array_equal(labels[0], [row['label'] for row in original_rows]):
        raise ValueError('Archived phase-six class labels differ from subtype labels.')
    subtypes = [np.array(original_subtypes)]
    rng = np.random.default_rng(SEED)
    assignments = []
    for phase, manifests in ((5, PRIOR_EXTERNAL), (6, FRESH_EXTERNAL)):
        for domain, manifest in enumerate(manifests, 1):
            rows = json.loads(manifest.read_text())['records']
            y = np.array([row['label'] for row in rows])
            group = np.array([str(row['record_id']) for row in rows])
            split = np.zeros(len(rows), dtype=bool)
            for label in range(4):
                indices = np.flatnonzero(y == label)
                if len(indices) != 30:
                    raise ValueError('Expected original balanced 30/class external cohort.')
                split[rng.permutation(indices)[:20]] = True
            subtype = external_subtypes(rows, manifest)
            new = extract_batches(paired_waveforms(rows, manifest.parent / 'records', all_leads=False))
            for part, values in zip(features, new, strict=True):
                part.append(values)
            labels.append(y)
            train.append(split)
            domains.append(np.full(len(rows), domain))
            ids.append(group)
            subtypes.append(subtype)
            assignments.extend({'domain': DOMAINS[domain], 'source_phase': phase, 'record_id': str(identifier),
                                'label': int(label), 'subtype': int(kind),
                                'split': 'train' if is_train else 'validation'}
                               for identifier, label, kind, is_train in zip(group, y, subtype, split, strict=True))
            manifest_hashes[str(manifest)] = digest(manifest)
            print('Development added', phase, DOMAINS[domain], len(rows), flush=True)
    combined = dict(zip(FEATURE_KEYS, [np.concatenate(part) for part in features], strict=True))
    combined.update({key: np.concatenate(part) for key, part in
                     zip(('labels', 'train', 'domains', 'record_ids', 'subtypes'),
                         (labels, train, domains, ids, subtypes), strict=True)})
    if len(set(combined['record_ids'])) != len(combined['record_ids']):
        raise ValueError('Duplicate development record.')
    output.mkdir(parents=True)
    np.savez_compressed(output / 'features.npz', **combined)
    write_json(output / 'split.json', {
        'seed': SEED, 'phase6_development_sha256': digest(previous_path),
        'source_manifests_sha256': manifest_hashes, 'additional_records': assignments,
        'subtype_encoding': {'0': 'non-BBB', '1': 'LBBB', '2': 'RBBB', '3': 'both'},
    })


def subtype_metrics(labels, subtype, scores):
    prediction = scores.argmax(1)
    result = {}
    for code, name in ((1, 'lbbb_only'), (2, 'rbbb_only'), (3, 'both')):
        mask = (labels == 3) & (subtype == code)
        total = int(mask.sum())
        correct = int((prediction[mask] == 3).sum())
        result[name] = {'support': total, 'correct_bbb': correct, 'recall': correct / total if total else None}
    return result


def model_scores(model, features):
    model.eval()
    with torch.inference_mode():
        return model(*[torch.from_numpy(array) for array in features])[0].numpy()


def contrastive_loss(representation, groups):
    normalized = F.normalize(representation, dim=1)
    similarity = normalized @ normalized.T / 0.15
    diagonal = torch.eye(len(groups), dtype=torch.bool, device=groups.device)
    positives = (groups[:, None] == groups[None, :]) & ~diagonal
    log_prob = similarity - torch.logsumexp(similarity.masked_fill(diagonal, -torch.inf), dim=1, keepdim=True)
    counts = positives.sum(dim=1)
    valid = counts > 0
    if not valid.any():
        return representation.sum() * 0
    return -(log_prob.masked_fill(~positives, 0).sum(dim=1)[valid] / counts[valid]).mean()


def rank_validation(labels, subtype, domains, predictions):
    report = domain_metrics(labels, predictions, domains)
    subgroup = subtype_metrics(labels, subtype, predictions)
    right_recall = subgroup['rbbb_only']['recall']
    return (*macro_rank(report), right_recall), report, subgroup


def fit_variant(spec, features, labels, subtypes, domains, train, baseline, epochs, output):
    name, feature_count, subtype_weight, contrastive_weight, hard = spec
    torch.manual_seed(SEED)
    rng = np.random.default_rng(SEED)
    model = SubtypeReadout(MorphologyReadout.load_checkpoint(PHASE6_CHECKPOINT), feature_count)
    tensors = tuple(torch.from_numpy(array) for array in features)
    model.set_scaler(tensors[-1][train])
    truth = torch.from_numpy(labels.astype(np.int64))
    subtype = torch.from_numpy(subtypes.astype(np.int64))
    targets = torch.stack(((subtype & 1) != 0, (subtype & 2) != 0), dim=1).float()
    contrastive_groups = torch.where(truth == 3, 2 + subtype, truth)
    anchor = torch.from_numpy(baseline.astype(np.float32))
    difficult = torch.from_numpy(np.where(baseline.argmax(1) != labels, 1.5, 1.0).astype(np.float32))
    optimizer = torch.optim.AdamW((p for p in model.parameters() if p.requires_grad), lr=6e-4, weight_decay=1e-3)
    groups = [np.flatnonzero(train & (domains == domain) & (labels == label))
              for domain in range(len(DOMAINS)) for label in range(4)]
    if any(not len(group) for group in groups):
        raise ValueError('Every train domain must have all four classes.')
    val_features = tuple(array[~train] for array in features)
    best, best_state, history = None, None, []
    for epoch in range(1, epochs + 1):
        model.train()
        losses = []
        for _ in range(int(np.ceil(train.sum() / 48))):
            idx = rng.permutation(np.concatenate([rng.choice(group, 4, replace=True) for group in groups]))
            prediction, auxiliary, representation = model(*[array[idx] for array in tensors])
            ce = F.cross_entropy(prediction, truth[idx], reduction='none')
            classification = (ce * difficult[idx]).mean() if hard else ce.mean()
            kd = F.kl_div(F.log_softmax(prediction / TEMPERATURE, dim=1),
                          F.softmax(anchor[idx] / TEMPERATURE, dim=1), reduction='batchmean') * TEMPERATURE ** 2
            loss = 0.9 * classification + 0.1 * kd
            if subtype_weight:
                mask = truth[idx] == 3
                loss = loss + subtype_weight * F.binary_cross_entropy_with_logits(auxiliary[mask], targets[idx][mask])
            if contrastive_weight:
                loss = loss + contrastive_weight * contrastive_loss(representation, contrastive_groups[idx])
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
            losses.append(float(loss.item()))
        if not np.isfinite(losses).all():
            raise ValueError(f'Non-finite loss: {name}')
        prediction = model_scores(model, val_features)
        rank, validation, subtype_report = rank_validation(labels[~train], subtypes[~train], domains[~train], prediction)
        history.append({'epoch': epoch, 'loss': float(np.mean(losses)), 'validation': validation,
                        'subtypes': subtype_report})
        if best is None or rank > best[0]:
            best = rank, epoch, validation, subtype_report
            best_state = deepcopy(model.state_dict())
    model.load_state_dict(best_state)
    path = output / f'{name}.pt'
    model.save_checkpoint(path)
    rank, epoch, validation, subtype_report = best
    print(name, 'epoch', epoch, 'validation rank', rank, flush=True)
    return {'feature_count': feature_count, 'subtype_weight': subtype_weight,
            'contrastive_weight': contrastive_weight, 'hard_mining': hard, 'best_epoch': epoch,
            'rank': rank, 'validation': validation, 'subtypes': subtype_report, 'history': history,
            'trainable_parameters': sum(p.numel() for p in model.parameters() if p.requires_grad),
            'sha256': digest(path)}


def train_models(epochs):
    source = PHASE7 / 'development/features.npz'
    output = PHASE7 / 'training'
    if output.exists():
        raise FileExistsError(output)
    with np.load(source, allow_pickle=False) as cache:
        features = tuple(cache[key] for key in FEATURE_KEYS)
        labels, subtypes, domains, train = (cache[key] for key in ('labels', 'subtypes', 'domains', 'train'))
    phase6_training = json.loads((PHASE6 / 'training/training_report.json').read_text())
    if (digest(PHASE6_CHECKPOINT) != phase6_training['variants']['interval_fusion']['checkpoint_sha256']
            or digest(PHASE5_CHECKPOINT) != phase6_training['phase5_sha256']):
        raise ValueError('Phase-six base differs from locked candidate.')
    phase5 = predict_cached(DistilledReadout.load_checkpoint(PHASE5_CHECKPOINT), features[0], features[1])
    phase6 = morphology_scores(MorphologyReadout.load_checkpoint(PHASE6_CHECKPOINT), features)
    baseline = {}
    for key, prediction in (('phase5', phase5), ('phase6', phase6)):
        rank, report, sub = rank_validation(labels[~train], subtypes[~train], domains[~train], prediction[~train])
        baseline[key] = {'rank': rank, 'validation': report, 'subtypes': sub}
    output.mkdir(parents=True)
    variants = {spec[0]: fit_variant(spec, features, labels, subtypes, domains, train, phase6, epochs, output)
                for spec in VARIANTS}
    selected = max(variants, key=lambda name: variants[name]['rank'])
    distribution = {
        split_name: {DOMAINS[domain]: {'total': int((split & (domains == domain)).sum()),
                                     'subtypes': np.bincount(subtypes[split & (domains == domain)], minlength=4).tolist()}
                     for domain in range(len(DOMAINS))}
        for split_name, split in (('train', train), ('validation', ~train))
    }
    report = {
        'protocol': 'fourclass_subtype_multitask_v1', 'seed': SEED, 'selected': selected,
        'selection': 'Equal-domain validation Macro-F1, tie: worst domain, then RBBB-only recall.',
        'phase5_sha256': digest(PHASE5_CHECKPOINT), 'phase6_sha256': digest(PHASE6_CHECKPOINT),
        'development_sha256': digest(source), 'split_sha256': digest(source.parent / 'split.json'),
        'distribution': distribution, 'baseline': baseline, 'variants': variants,
        'hyperparameters': {'epochs': epochs, 'lr': 0.0006, 'weight_decay': 0.001, 'batch_size': 48,
                            'per_domain_per_class': 4, 'dropout': 0.2, 'anchor_kd_weight': 0.1,
                            'temperature': TEMPERATURE, 'contrastive_temperature': 0.15, 'hard_weight': 1.5},
    }
    write_json(output / 'training_report.json', report)
    print('Locked', selected, 'baseline', {name: value['rank'] for name, value in baseline.items()}, flush=True)


def verify():
    output = PHASE7 / 'results'
    if output.exists():
        raise FileExistsError(output)
    training_path = PHASE7 / 'training/training_report.json'
    training = json.loads(training_path.read_text())
    if (training['phase5_sha256'] != digest(PHASE5_CHECKPOINT)
            or training['phase6_sha256'] != digest(PHASE6_CHECKPOINT)):
        raise ValueError('Previous checkpoint changed.')
    phase5 = DistilledReadout.load_checkpoint(PHASE5_CHECKPOINT)
    phase6 = MorphologyReadout.load_checkpoint(PHASE6_CHECKPOINT)
    candidates = {}
    for name, variant in training['variants'].items():
        path = training_path.parent / f'{name}.pt'
        if variant['sha256'] != digest(path):
            raise ValueError('Changed candidate checkpoint.')
        candidates[name] = SubtypeReadout.load_checkpoint(path)
    locked = training['selected']
    development = PHASE7 / 'development/features.npz'
    if (training['development_sha256'] != digest(development)
            or training['split_sha256'] != digest(development.parent / 'split.json')):
        raise ValueError('Development cache changed after candidate selection.')
    with np.load(development, allow_pickle=False) as dev:
        excluded = set(dev['record_ids'])
    results, labels_parts, subtype_parts, score_parts, predictions = {}, [], [], {}, {}
    timings = {}
    for domain, folder in enumerate(('georgia', 'chapman'), 1):
        manifest = PHASE7 / folder / 'manifest.json'
        document = json.loads(manifest.read_text())
        rows = document['records']
        domain_name = DOMAINS[domain]
        ids = [row['record_id'] for row in rows]
        labels = np.array([row['label'] for row in rows])
        if (document['source']['dataset'] != domain_name or document['partition'] != 'unseen_external_test'
                or excluded.intersection(ids) or len(set(ids)) != len(ids)
                or np.bincount(labels, minlength=4).tolist() != [30] * 4):
            raise ValueError('Fresh external manifest mismatch or development overlap.')
        subtypes = external_subtypes(rows, manifest)
        signals = paired_waveforms(rows, manifest.parent / 'records', all_leads=False)
        features = extract_batches(signals)
        current = {
            'b_deployed': readout_scores(features[0], _load_assets()),
            'phase5': predict_cached(phase5, features[0], features[1]),
            'phase6': morphology_scores(phase6, features),
        }
        current.update({key: model_scores(model, features) for key, model in candidates.items()})
        indices = np.linspace(0, len(labels) - 1, 12, dtype=int)
        actual = candidates[locked].score_windows(signals[indices])
        delta = float(np.abs(actual - current[locked][indices]).max())
        if delta > 2e-4 or not np.array_equal(actual.argmax(1), current[locked][indices].argmax(1)):
            raise ValueError('Waveform inference mismatch.')
        results[domain_name] = {
            'manifest_sha256': digest(manifest), 'metrics': {name: metrics(labels, value) for name, value in current.items()},
            'subtypes': {name: subtype_metrics(labels, subtypes, value) for name, value in current.items()},
            'delta_vs_phase5_95pct': paired_interval(labels, current['phase5'], current[locked]),
            'delta_vs_phase6_95pct': paired_interval(labels, current['phase6'], current[locked]),
            'waveform_parity': {'records': len(indices), 'max_logit_delta': delta, 'classes_equal': True},
        }
        if not timings:
            for name, model in (('phase5', phase5), ('phase6', phase6), (locked, candidates[locked])):
                model.score_windows(signals[:1])
                elapsed = []
                for index in indices:
                    start = perf_counter()
                    model.score_windows(signals[index:index + 1])
                    elapsed.append((perf_counter() - start) * 1000)
                timings[name] = {'median_ms': float(np.median(elapsed)), 'p95_ms': float(np.percentile(elapsed, 95)),
                                 'windows': len(elapsed)}
        labels_parts.append(labels)
        subtype_parts.append(subtypes)
        predictions[f'{domain_name}_labels'] = labels
        predictions[f'{domain_name}_subtypes'] = subtypes
        predictions[f'{domain_name}_record_ids'] = np.array(ids)
        for name, value in current.items():
            score_parts.setdefault(name, []).append(value)
            predictions[f'{domain_name}_{name}'] = value
        print(domain_name, {name: round(value['macro_f1'], 4)
                            for name, value in results[domain_name]['metrics'].items()}, flush=True)
    labels, subtypes = np.concatenate(labels_parts), np.concatenate(subtype_parts)
    all_scores = {key: np.concatenate(values) for key, values in score_parts.items()}
    pooled = {key: metrics(labels, values) for key, values in all_scores.items()}
    subgroup = {key: subtype_metrics(labels, subtypes, values) for key, values in all_scores.items()}
    delta5 = paired_interval(labels, all_scores['phase5'], all_scores[locked])
    delta6 = paired_interval(labels, all_scores['phase6'], all_scores[locked])
    passes = (delta5[0] > 0 and pooled[locked]['macro_f1'] >= pooled['phase6']['macro_f1']
              and pooled[locked]['per_class']['bbb']['recall'] > pooled['phase5']['per_class']['bbb']['recall']
              and all(item['metrics'][locked]['macro_f1'] >= item['metrics']['phase5']['macro_f1']
                      for item in results.values()))
    report = {
        'protocol': training['protocol'], 'training_report_sha256': digest(training_path), 'selected': locked,
        'by_domain': results, 'pooled_metrics': pooled, 'subtypes': subgroup,
        'mean_domain_macro_f1': {key: float(np.mean([item['metrics'][key]['macro_f1']
                                                   for item in results.values()])) for key in pooled},
        'delta_vs_phase5_95pct': delta5, 'delta_vs_phase6_95pct': delta6,
        'cpu_timing': timings, 'threads': torch.get_num_threads(),
        'decision': 'verified_candidate' if passes else 'retain_phase5',
    }
    output.mkdir(parents=True)
    np.savez_compressed(output / 'predictions.npz', **predictions)
    write_json(output / 'report.json', report)
    print('Pooled Macro-F1', {key: value['macro_f1'] for key, value in pooled.items()},
          'intervals', delta5, delta6, 'decision', report['decision'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('cache', 'train', 'verify'))
    parser.add_argument('--epochs', type=int, default=30)
    parser.add_argument('--threads', type=int, default=4)
    args = parser.parse_args()
    if args.epochs < 1 or args.threads < 1:
        parser.error('Positive epochs and threads are required.')
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    if args.mode == 'cache':
        prepare()
    elif args.mode == 'train':
        train_models(args.epochs)
    else:
        verify()


if __name__ == '__main__':
    main()
