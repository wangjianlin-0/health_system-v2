"""Continue the four-class distillation with balanced sources and gradient reversal."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
import torch
from torch import nn
from torch.nn import functional as F

from ai_model.eval.openecg_crosslead_distill import (
    evaluate_cohort, load_caches, predict_cached, write_json, SEED, TEMPERATURE,
)
from ai_model.eval.openecg_distill_features import (
    founder_preprocess, load_founder, paired_waveforms, FOUNDER_SHA256,
)
from ai_model.eval.openecg_fourclass_experiment import metrics, readout_scores
from ai_model.eval.openecg_retune_avb import paired_interval
from ai_model.inference.openecg_distilled import DistilledReadout, extract_student_features
from ai_model.inference.openecg_fourclass import _load_assets, CODEC_SHA256, READOUT_SHA256
from ai_model.inference.openecg_features import LABELS


DOMAINS = ('PTB-XL', 'Georgia G12EC', 'Chapman-Shaoxing')


def cache_domains(args):
    if args.output_dir.exists():
        raise FileExistsError(args.output_dir)
    label, train, embedding, stats, teacher, manifest_hash = load_caches(
        args.student_features, args.teacher_features, args.manifest,
    )
    domain_parts = [np.zeros(len(label), dtype=np.int64)]
    label_parts, train_parts = [label], [train]
    student_parts, stats_parts, teacher_parts = [embedding], [stats], [teacher]
    generator = np.random.default_rng(SEED)
    teacher_model = load_founder(args.founder_dir)
    history = {}
    for domain_id, manifest_path in enumerate(args.historical_manifest, 1):
        manifest = json.loads(manifest_path.read_text())
        if manifest['source']['dataset'] != DOMAINS[domain_id]:
            raise ValueError('Expected historical Georgia, then historical Chapman.')
        rows = manifest['records']
        truth = np.array([row['label'] for row in rows])
        train_mask = np.zeros(len(rows), dtype=bool)
        for label_id in range(len(LABELS)):
            group = np.flatnonzero(truth == label_id)
            if len(group) != 30:
                raise ValueError('Expected thirty historical records per class.')
            train_mask[generator.permutation(group)[:20]] = True
        history[DOMAINS[domain_id]] = {
            'manifest_sha256': sha256(manifest_path.read_bytes()).hexdigest(),
            'records': [{'record_id': row['record_id'], 'label': row['label'],
                         'split': 'train' if train_mask[i] else 'validation'} for i, row in enumerate(rows)],
        }
        waves = paired_waveforms(rows, manifest_path.parent / 'records')
        h, pooled, _ = extract_student_features(np.ascontiguousarray(waves[:, 1]), batch_size=12)
        teacher_features = []
        with torch.inference_mode():
            for start in range(0, len(waves), 12):
                batch = torch.from_numpy(np.stack([founder_preprocess(wave) for wave in waves[start:start + 12]]))
                teacher_features.append(teacher_model(batch)[1].cpu().numpy())
        student_parts.append(h)
        stats_parts.append(pooled)
        teacher_parts.append(np.concatenate(teacher_features))
        domain_parts.append(np.full(len(rows), domain_id))
        label_parts.append(truth)
        train_parts.append(train_mask)
        print('Prepared historical development domain:', DOMAINS[domain_id], flush=True)
    args.output_dir.mkdir(parents=True)
    np.savez_compressed(args.output_dir / 'features.npz', embedding=np.concatenate(student_parts),
                        statistics=np.concatenate(stats_parts), teacher=np.concatenate(teacher_parts),
                        labels=np.concatenate(label_parts), train=np.concatenate(train_parts),
                        domains=np.concatenate(domain_parts))
    write_json(args.output_dir / 'split.json', {
        'ptbxl_development_manifest_sha256': manifest_hash, 'historical_domains': history,
        'codec_sha256': CODEC_SHA256, 'teacher_sha256': FOUNDER_SHA256, 'readout_sha256': READOUT_SHA256,
        'seed': SEED,
    })


def domain_metrics(labels, scores, domains):
    return {name: metrics(labels[domains == i], scores[domains == i]) for i, name in enumerate(DOMAINS)}


def macro_rank(report):
    values = [value['macro_f1'] for value in report.values()]
    return float(np.mean(values)), float(min(values))


def fit_teacher(embedding, labels, domains, train, output):
    scaler = StandardScaler()
    features = scaler.fit(embedding[train]).transform(embedding)
    weights = np.zeros(len(labels))
    for i in range(len(DOMAINS)):
        mask = train & (domains == i)
        weights[mask] = train.sum() / (len(DOMAINS) * mask.sum())
    trials, best = [], None
    for strength in (0.01, 0.03, 0.1, 0.3, 1.0):
        classifier = LogisticRegression(C=strength, max_iter=2000).fit(
            features[train], labels[train], sample_weight=weights[train],
        )
        logits = classifier.decision_function(features)
        validation = domain_metrics(labels[~train], logits[~train], domains[~train])
        rank = macro_rank(validation)
        trials.append({'C': strength, 'validation': validation, 'equal_domain_macro_f1': rank[0]})
        if best is None or rank > best[0]:
            best = rank, classifier, strength, validation, logits
    rank, classifier, strength, validation, logits = best
    np.savez_compressed(output / 'teacher_readout.npz', mean=scaler.mean_, scale=scaler.scale_,
                        coef=classifier.coef_, intercept=classifier.intercept_)
    return logits.astype(np.float32), {'C': strength, 'validation': validation,
                                       'equal_domain_macro_f1': rank[0], 'trials': trials}


class GradientReversal(torch.autograd.Function):
    @staticmethod
    def forward(ctx, values):
        return values.view_as(values)

    @staticmethod
    def backward(ctx, gradient):
        return -gradient


def fit_variant(name, domain_weight, phase4, x, sums, labels, domains, train, soft_targets, epochs, output):
    torch.manual_seed(SEED)
    generator = np.random.default_rng(SEED)
    student = DistilledReadout.load_checkpoint(phase4)
    classifier = nn.Sequential(nn.Linear(128, 32), nn.ReLU(), nn.Linear(32, len(DOMAINS))) if domain_weight else None
    parameters = [
        {'params': list(student.down.parameters()) + list(student.up.parameters()), 'lr': 2.5e-4},
        {'params': student.head.parameters(), 'lr': 5e-4},
    ]
    if classifier is not None:
        parameters.append({'params': classifier.parameters(), 'lr': 1e-3})
    optimizer = torch.optim.AdamW(parameters, weight_decay=1e-3)
    x_tensor, stat_tensor = torch.from_numpy(x), torch.from_numpy(sums)
    truth = torch.from_numpy(labels.astype(np.int64))
    domain_tensor = torch.from_numpy(domains.astype(np.int64))
    teacher = torch.from_numpy(soft_targets)
    indices = [np.flatnonzero(train & (domains == i)) for i in range(len(DOMAINS))]
    steps = int(np.ceil(train.sum() / 36))
    best, best_state, history = None, None, []
    for epoch in range(1, epochs + 1):
        losses, domain_losses = [], []
        for _ in range(steps):
            idx = np.concatenate([generator.choice(group, 12, replace=True) for group in indices])
            idx = generator.permutation(idx)
            scores, hidden = student(x_tensor[idx], stat_tensor[idx])
            classification = F.cross_entropy(scores, truth[idx])
            distillation = F.kl_div(F.log_softmax(scores / TEMPERATURE, dim=1),
                                    F.softmax(teacher[idx] / TEMPERATURE, dim=1),
                                    reduction='batchmean') * TEMPERATURE ** 2
            loss = 0.5 * (classification + distillation)
            if classifier is not None:
                domain_loss = F.cross_entropy(classifier(GradientReversal.apply(hidden)), domain_tensor[idx])
                loss = loss + domain_weight * domain_loss
                domain_losses.append(float(domain_loss.item()))
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
            losses.append(float(loss.item()))
        if not np.isfinite(losses).all():
            raise ValueError(f'Non-finite loss in {name}')
        scores = predict_cached(student, x[~train], sums[~train])
        report = domain_metrics(labels[~train], scores, domains[~train])
        rank = macro_rank(report)
        history.append({'epoch': epoch, 'loss': float(np.mean(losses)), 'validation': report,
                        'domain_loss': float(np.mean(domain_losses)) if domain_losses else None})
        if best is None or rank > best[0]:
            best, best_state = (rank, epoch, report), deepcopy(student.state_dict())
    student.load_state_dict(best_state)
    checkpoint = output / f'{name}.pt'
    student.save_checkpoint(checkpoint)
    rank, epoch, validation = best
    print(name, 'best epoch', epoch, 'mean validation Macro-F1', rank[0], flush=True)
    return {'domain_weight': domain_weight, 'best_epoch': epoch, 'validation': validation,
            'equal_domain_macro_f1': rank[0], 'worst_domain_macro_f1': rank[1],
            'checkpoint_sha256': sha256(checkpoint.read_bytes()).hexdigest(), 'history': history}


def train_domains(args):
    if args.output_dir.exists():
        raise FileExistsError(args.output_dir)
    with np.load(args.cache / 'features.npz', allow_pickle=False) as cache:
        x, sums, teacher = cache['embedding'], cache['statistics'], cache['teacher']
        labels, train, domains = cache['labels'], cache['train'], cache['domains']
    if (x.shape != (len(labels), 128) or sums.shape != (len(labels), 640)
            or teacher.shape != (len(labels), 1024) or train.dtype != np.bool_
            or domains.shape != labels.shape or not all(np.isfinite(a).all() for a in (x, sums, teacher))):
        raise ValueError('Invalid multi-domain feature cache.')
    for i in range(len(DOMAINS)):
        for split in (train, ~train):
            if set(labels[split & (domains == i)]) != set(range(len(LABELS))):
                raise ValueError('Each development source and split must have all four classes.')
    split = json.loads((args.cache / 'split.json').read_text())
    if (split['codec_sha256'] != CODEC_SHA256 or split['teacher_sha256'] != FOUNDER_SHA256
            or split['readout_sha256'] != READOUT_SHA256):
        raise ValueError('Invalid multi-domain cache model fingerprint.')
    args.output_dir.mkdir(parents=True)
    stage4 = DistilledReadout.load_checkpoint(args.phase4)
    baseline = domain_metrics(labels[~train], readout_scores(x[~train], _load_assets()), domains[~train])
    previous = domain_metrics(labels[~train], predict_cached(stage4, x[~train], sums[~train]), domains[~train])
    soft, teacher_report = fit_teacher(teacher, labels, domains, train, args.output_dir)
    variants = {
        name: fit_variant(name, weight, args.phase4, x, sums, labels, domains, train, soft, args.epochs, args.output_dir)
        for name, weight in (('balanced_distill', 0), ('adversarial_005', 0.05), ('adversarial_015', 0.15))
    }
    selected = max(variants, key=lambda name: (
        variants[name]['equal_domain_macro_f1'], variants[name]['worst_domain_macro_f1'],
    ))
    provenance = {
        'protocol': 'crosslead_domain_adversarial_v1', 'codec_sha256': CODEC_SHA256,
        'readout_sha256': READOUT_SHA256, 'teacher_sha256': FOUNDER_SHA256,
        'development_split_sha256': sha256((args.cache / 'split.json').read_bytes()).hexdigest(),
        'development_features_sha256': sha256((args.cache / 'features.npz').read_bytes()).hexdigest(),
        'phase4_sha256': sha256(args.phase4.read_bytes()).hexdigest(),
        'train_counts': {name: int((train & (domains == i)).sum()) for i, name in enumerate(DOMAINS)},
        'validation_counts': {name: int((~train & (domains == i)).sum()) for i, name in enumerate(DOMAINS)},
        'teacher': teacher_report, 'baseline': baseline, 'phase4': previous, 'variants': variants,
        'selected': selected, 'selection_rule': 'Highest mean validation Macro-F1 with equal domain weight, tie: worst domain.',
        'hyperparameters': {'epochs': args.epochs, 'samples_per_domain_per_batch': 12,
                            'adapter_lr': 2.5e-4, 'head_lr': 5e-4, 'domain_lr': 1e-3,
                            'temperature': TEMPERATURE, 'kd_weight': 0.5, 'weight_decay': 1e-3, 'seed': SEED},
    }
    write_json(args.output_dir / 'training_report.json', provenance)
    print('Locked candidate:', selected, flush=True)


def verify_domains(args):
    training_file = args.training_dir / 'training_report.json'
    training = json.loads(training_file.read_text())
    if (training['phase4_sha256'] != sha256(args.phase4.read_bytes()).hexdigest()
            or training['development_split_sha256'] != sha256(args.split.read_bytes()).hexdigest()):
        raise ValueError('The frozen development inputs differ from the training report.')
    candidates = {'phase4_distill': DistilledReadout.load_checkpoint(args.phase4)}
    for name, variant in training['variants'].items():
        checkpoint = args.training_dir / f'{name}.pt'
        if variant['checkpoint_sha256'] != sha256(checkpoint.read_bytes()).hexdigest():
            raise ValueError(f'Changed candidate checkpoint: {name}')
        candidates[name] = DistilledReadout.load_checkpoint(checkpoint)
    old = json.loads(args.split.read_text())['historical_domains']
    results, predictions, pooled_labels, pooled_scores = {}, {}, [], {}
    selected = training['selected']
    for manifest_path in args.holdout_manifest:
        manifest = json.loads(manifest_path.read_text())
        name = manifest['source']['dataset']
        rows = manifest['records']
        previous_ids = {row['record_id'] for row in old[name]['records']}
        ids = {row['record_id'] for row in rows}
        if ids & previous_ids or len(ids) != len(rows) or {row['label'] for row in rows} != set(range(len(LABELS))):
            raise ValueError(f'Invalid disjoint holdout for {name}')
        labels, scores, report = evaluate_cohort(rows, manifest_path.parent / 'records', candidates)
        report['manifest_sha256'] = sha256(manifest_path.read_bytes()).hexdigest()
        report['delta_95pct_vs_b'] = paired_interval(labels, scores['b_deployed'], scores[selected])
        report['delta_95pct_vs_phase4'] = paired_interval(labels, scores['phase4_distill'], scores[selected])
        results[name] = report
        pooled_labels.append(labels)
        for key, value in scores.items():
            pooled_scores.setdefault(key, []).append(value)
            predictions[f'{name}_{key}'] = value
        predictions[f'{name}_labels'] = labels
        predictions[f'{name}_record_ids'] = np.array([row['record_id'] for row in rows])
        print(name, {key: value['macro_f1'] for key, value in report['metrics'].items()}, flush=True)
    if set(results) != set(DOMAINS[1:]):
        raise ValueError('Both external sources must be verified.')
    labels = np.concatenate(pooled_labels)
    scores = {name: np.concatenate(values) for name, values in pooled_scores.items()}
    mean = {key: float(np.mean([report['metrics'][key]['macro_f1'] for report in results.values()])) for key in scores}
    interval = paired_interval(labels, scores['phase4_distill'], scores[selected])
    report = {
        'protocol': training['protocol'], 'training_report_sha256': sha256(training_file.read_bytes()).hexdigest(),
        'selected': selected, 'by_domain': results, 'equal_domain_mean_macro_f1': mean,
        'pooled_macro_f1_delta_vs_phase4_95pct': interval,
        'pooled_metrics': {key: metrics(labels, value) for key, value in scores.items()},
        'decision': 'verified_candidate' if interval[0] > 0 and all(
            data['metrics'][selected]['macro_f1'] >= data['metrics']['phase4_distill']['macro_f1']
            for data in results.values()
        ) else 'keep_current_b',
    }
    args.output_dir.mkdir(parents=True, exist_ok=False)
    np.savez_compressed(args.output_dir / 'predictions.npz', **predictions)
    write_json(args.output_dir / 'report.json', report)
    print('Mean domain Macro-F1:', mean, 'paired interval:', interval, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    cache = modes.add_parser('cache')
    for name in ('student-features', 'teacher-features', 'manifest', 'founder-dir', 'output-dir'):
        cache.add_argument(f'--{name}', type=Path, required=True)
    cache.add_argument('--historical-manifest', type=Path, action='append', required=True)
    fit = modes.add_parser('train')
    for name in ('cache', 'phase4', 'output-dir'):
        fit.add_argument(f'--{name}', type=Path, required=True)
    fit.add_argument('--epochs', type=int, default=30)
    verify = modes.add_parser('verify')
    for name in ('training-dir', 'phase4', 'split', 'output-dir'):
        verify.add_argument(f'--{name}', type=Path, required=True)
    verify.add_argument('--holdout-manifest', type=Path, action='append', required=True)
    for mode in (cache, fit, verify):
        mode.add_argument('--threads', type=int, default=4)
    args = parser.parse_args()
    if args.threads < 1:
        parser.error('Positive threads required.')
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    if args.mode == 'cache':
        if len(args.historical_manifest) != 2:
            parser.error('Pass the two historical domain manifests in order.')
        cache_domains(args)
    elif args.mode == 'train':
        if args.epochs < 1:
            parser.error('Positive epochs required.')
        train_domains(args)
    else:
        if len(args.holdout_manifest) != 2:
            parser.error('Pass the two new domain manifests.')
        verify_domains(args)


if __name__ == '__main__':
    main()
