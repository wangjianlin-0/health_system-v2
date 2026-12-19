"""Train and verify four-class cross-lead distillation with an ECGFounder teacher."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
from sklearn.decomposition import PCA
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
import torch
from torch import nn
from torch.nn import functional as F

from ai_model.eval.openecg_distill_features import FOUNDER_SHA256, paired_waveforms
from ai_model.eval.openecg_fourclass_experiment import metrics, read_manifest, readout_scores
from ai_model.eval.openecg_retune_avb import paired_interval
from ai_model.inference.openecg_distilled import DistilledReadout, extract_student_features
from ai_model.inference.openecg_fourclass import CODEC_SHA256, READOUT_SHA256, _load_assets
from ai_model.inference.openecg_features import LABELS


SEED = 20261217
RANK = 4
ALPHA = 4
TEMPERATURE = 3.0
FEATURE_DIM = 32


def write_json(path, payload):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, indent=2)
        stream.write('\n')


def load_caches(student_path, teacher_path, manifest_path):
    rows, _, manifest_hash = read_manifest(manifest_path, ('train', 'validation'))
    labels = np.array([row['label'] for row in rows])
    train = np.array([row['split'] == 'train' for row in rows])
    identifiers = np.array([str(row['record_id']) for row in rows])
    with np.load(student_path, allow_pickle=False) as s, np.load(teacher_path, allow_pickle=False) as t:
        for archive in (s, t):
            if (archive['manifest_sha256'].item() != manifest_hash
                    or not np.array_equal(archive['record_ids'], identifiers)
                    or not np.array_equal(archive['labels'], labels)
                    or not np.array_equal(archive['train'], train)):
                raise ValueError('The paired feature cache is not aligned to the frozen development manifest.')
        if s['codec_sha256'].item() != CODEC_SHA256 or t['teacher_sha256'].item() != FOUNDER_SHA256:
            raise ValueError('Feature cache model fingerprint mismatch.')
        embedding, statistics, teacher = s['embedding'], s['statistics'], t['embedding']
    if (embedding.shape != (len(rows), 128) or statistics.shape != (len(rows), 640)
            or teacher.shape != (len(rows), 1024)
            or not all(np.isfinite(x).all() for x in (embedding, statistics, teacher))):
        raise ValueError('Feature cache has invalid dimensions or values.')
    return labels, train, embedding, statistics, teacher, manifest_hash


def teacher_readout(embedding, labels, train, output):
    scaler = StandardScaler()
    standardized = scaler.fit(embedding[train]).transform(embedding)
    best = None
    trials = []
    for c in (0.01, 0.03, 0.1, 0.3, 1.0):
        learner = LogisticRegression(C=c, max_iter=2000).fit(standardized[train], labels[train])
        val = metrics(labels[~train], learner.decision_function(standardized[~train]))
        trials.append({'C': c, 'validation': val})
        if best is None or val['macro_f1'] > best[0]:
            best = val['macro_f1'], c, learner, val
    _, c, learner, validation = best
    logits = learner.decision_function(standardized).astype(np.float32)
    pca = PCA(n_components=FEATURE_DIM, whiten=True, svd_solver='randomized', random_state=SEED)
    pca.fit(standardized[train])
    targets = pca.transform(standardized).astype(np.float32)
    np.savez_compressed(output / 'teacher_readout.npz', mean=scaler.mean_, scale=scaler.scale_,
                        coef=learner.coef_, intercept=learner.intercept_, pca_mean=pca.mean_,
                        pca_components=pca.components_, pca_variance=pca.explained_variance_)
    return logits, targets, {'selected_C': c, 'validation': validation, 'trials': trials}


def predict_cached(model, embedding, statistics):
    with torch.inference_mode():
        return model(torch.from_numpy(embedding), torch.from_numpy(statistics))[0].numpy()


def fit_student(name, embedding, statistics, labels, train, teacher, targets, epochs, output,
                logit_weight, feature_weight):
    torch.manual_seed(SEED)
    generator = np.random.default_rng(SEED)
    model = DistilledReadout(rank=RANK, alpha=ALPHA)
    projection = nn.Linear(128, FEATURE_DIM) if feature_weight else None
    groups = [
        {'params': list(model.down.parameters()) + list(model.up.parameters()), 'lr': 5e-4},
        {'params': model.head.parameters(), 'lr': 1e-3},
    ]
    if projection is not None:
        groups.append({'params': projection.parameters(), 'lr': 1e-3})
    optimizer = torch.optim.AdamW(groups, weight_decay=1e-3)
    x = torch.from_numpy(embedding)
    stats = torch.from_numpy(statistics)
    truth = torch.from_numpy(labels.astype(np.int64))
    soft = torch.from_numpy(teacher)
    representations = torch.from_numpy(targets)
    train_indices = np.flatnonzero(train)
    history, best, best_state = [], None, None
    for epoch in range(1, epochs + 1):
        permutation = generator.permutation(train_indices)
        losses = []
        for start in range(0, len(permutation), 32):
            idx = permutation[start:start + 32]
            scores, hidden = model(x[idx], stats[idx])
            classification = F.cross_entropy(scores, truth[idx])
            loss = (1 - logit_weight) * classification
            if logit_weight:
                soft_loss = F.kl_div(F.log_softmax(scores / TEMPERATURE, dim=1),
                                     F.softmax(soft[idx] / TEMPERATURE, dim=1),
                                     reduction='batchmean') * TEMPERATURE ** 2
                loss = loss + logit_weight * soft_loss
            if feature_weight:
                feature_loss = (1 - F.cosine_similarity(projection(hidden), representations[idx], dim=1)).mean()
                loss = loss + feature_weight * feature_loss
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
            losses.append(float(loss.item()))
        if not np.isfinite(losses).all():
            raise ValueError(f'Non-finite training loss in {name}')
        scores = predict_cached(model, embedding[~train], statistics[~train])
        validation = metrics(labels[~train], scores)
        entry = {'epoch': epoch, 'training_loss': float(np.mean(losses)), 'validation': validation}
        history.append(entry)
        if best is None or validation['macro_f1'] > best['validation']['macro_f1']:
            best = entry
            best_state = deepcopy(model.state_dict())
    model.load_state_dict(best_state)
    model.save_checkpoint(output / f'{name}.pt')
    parameter_count = sum(value.numel() for value in model.parameters())
    projection_count = sum(value.numel() for value in projection.parameters()) if projection is not None else 0
    print(name, 'best epoch:', best['epoch'], 'validation Macro-F1:', best['validation']['macro_f1'], flush=True)
    return {'name': name, 'logit_weight': logit_weight, 'feature_weight': feature_weight,
            'trainable_student_parameters': parameter_count, 'training_projection_parameters': projection_count,
            'validation': best['validation'], 'best_epoch': best['epoch'], 'history': history,
            'encoder_update_norm': float(model.merged_delta().detach().norm())}


def train(args):
    if args.output_dir.exists():
        raise FileExistsError(args.output_dir)
    labels, is_train, embedding, statistics, teacher_embedding, manifest_hash = load_caches(
        args.student_features, args.teacher_features, args.manifest,
    )
    args.output_dir.mkdir(parents=True)
    teacher, targets, teacher_report = teacher_readout(teacher_embedding, labels, is_train, args.output_dir)
    baseline_scores = readout_scores(embedding[~is_train], _load_assets())
    baseline = metrics(labels[~is_train], baseline_scores)
    print('Teacher validation:', teacher_report['validation']['macro_f1'],
          'B validation:', baseline['macro_f1'], flush=True)
    configs = (
        ('peft_supervised', 0.0, 0.0),
        ('distill_logits', 0.5, 0.0),
        ('distill_logits_features', 0.5, 0.1),
    )
    variants = {name: fit_student(name, embedding, statistics, labels, is_train, teacher, targets,
                                  args.epochs, args.output_dir, logit, feature)
                for name, logit, feature in configs}
    # Lock the best distilled configuration from the development validation only.
    selected = max(('distill_logits', 'distill_logits_features'),
                   key=lambda name: variants[name]['validation']['macro_f1'])
    result = {
        'protocol': 'crosslead_fourclass_lora_v1', 'labels': LABELS,
        'development_manifest_sha256': manifest_hash,
        'student_features_sha256': sha256(args.student_features.read_bytes()).hexdigest(),
        'teacher_features_sha256': sha256(args.teacher_features.read_bytes()).hexdigest(),
        'codec_sha256': CODEC_SHA256, 'readout_sha256': READOUT_SHA256, 'teacher_sha256': FOUNDER_SHA256,
        'train_records': int(is_train.sum()), 'validation_records': int((~is_train).sum()),
        'teacher': teacher_report, 'baseline': baseline, 'variants': variants,
        'selected_distilled_variant': selected, 'selection_rule': 'Highest validation Macro-F1 among distilled variants.',
        'hyperparameters': {'rank': RANK, 'alpha': ALPHA, 'temperature': TEMPERATURE,
                            'feature_dim': FEATURE_DIM, 'epochs': args.epochs, 'seed': SEED,
                            'batch_size': 32, 'adapter_lr': 5e-4, 'head_lr': 1e-3, 'weight_decay': 1e-3},
        'checkpoints_sha256': {name: sha256((args.output_dir / f'{name}.pt').read_bytes()).hexdigest()
                               for name in variants},
    }
    write_json(args.output_dir / 'training_report.json', result)
    print('Locked candidate:', selected, flush=True)


def evaluate_cohort(rows, records_root, candidates):
    signals = paired_waveforms(rows, records_root, all_leads=False)
    labels = np.array([row['label'] for row in rows])
    embeddings, statistics, native = [], [], []
    for start in range(0, len(signals), 64):
        part = extract_student_features(signals[start:start + 64], batch_size=12)
        embeddings.append(part[0])
        statistics.append(part[1])
        native.append(part[2])
    embedding = np.concatenate(embeddings)
    sums = np.concatenate(statistics)
    scores = {'b_deployed': readout_scores(embedding, _load_assets())}
    scores.update({name: predict_cached(model, embedding, sums) for name, model in candidates.items()})
    # Check the exported PEFT weights through the actual window-to-score model.
    indices = np.linspace(0, len(labels) - 1, min(12, len(labels)), dtype=int)
    parity = {}
    for name, model in candidates.items():
        actual = model.score_windows(signals[indices])
        expected = scores[name][indices]
        maximum = float(np.abs(actual - expected).max())
        if not np.array_equal(actual.argmax(1), expected.argmax(1)) or maximum > 2e-4:
            raise ValueError(f'Merged encoder inference disagrees with cached scores for {name}: {maximum}')
        parity[name] = {'records': len(indices), 'max_logit_delta': maximum, 'classes_equal': True}
    return labels, scores, {
        'metrics': {name: metrics(labels, value) for name, value in scores.items()},
        'merged_inference_parity': parity,
    }


def verify(args):
    training_path = args.training_dir / 'training_report.json'
    training = json.loads(training_path.read_text())
    if (training['codec_sha256'] != CODEC_SHA256 or training['readout_sha256'] != READOUT_SHA256
            or training['teacher_sha256'] != FOUNDER_SHA256):
        raise ValueError('Training report does not match the frozen models.')
    candidates = {}
    for name, digest in training['checkpoints_sha256'].items():
        checkpoint = args.training_dir / f'{name}.pt'
        if sha256(checkpoint.read_bytes()).hexdigest() != digest:
            raise ValueError(f'Checkpoint changed after development selection: {name}')
        candidates[name] = DistilledReadout.load_checkpoint(checkpoint)
    _, development_patients, development_hash = read_manifest(args.manifest, ('train', 'validation'))
    if development_hash != training['development_manifest_sha256']:
        raise ValueError('The development manifest differs from the frozen training report.')
    rows, heldout_patients, heldout_hash = read_manifest(args.holdout_manifest, ('test',))
    if heldout_patients & development_patients:
        raise ValueError('Held-out patients overlap development data.')
    labels, scores, output = evaluate_cohort(rows, args.holdout_root, candidates)
    selected = training['selected_distilled_variant']
    output['holdout_manifest_sha256'] = heldout_hash
    output['selected_variant'] = selected
    output['training_report_sha256'] = sha256(training_path.read_bytes()).hexdigest()
    output['macro_f1_delta'] = output['metrics'][selected]['macro_f1'] - output['metrics']['b_deployed']['macro_f1']
    output['macro_f1_delta_95pct'] = paired_interval(labels, scores['b_deployed'], scores[selected])
    output['decision'] = 'verified_candidate' if output['macro_f1_delta_95pct'][0] > 0 else 'keep_current_b'
    output['historical_external'] = {}
    previous_predictions = {}
    for manifest_path in args.historical_manifest:
        manifest = json.loads(manifest_path.read_text())
        name = manifest['source']['dataset']
        external_rows = manifest['records']
        if (len({row['record_id'] for row in external_rows}) != len(external_rows)
                or {row['label'] for row in external_rows} != set(range(len(LABELS)))):
            raise ValueError(f'Invalid historical evaluation manifest: {manifest_path}')
        external_labels, external_scores, external_report = evaluate_cohort(
            external_rows, manifest_path.parent / 'records', candidates,
        )
        external_report['manifest_sha256'] = sha256(manifest_path.read_bytes()).hexdigest()
        external_report['scope'] = 'Historical cross-cohort records; excluded from fourth-round student and teacher fitting.'
        external_report['macro_f1_delta_95pct'] = paired_interval(
            external_labels, external_scores['b_deployed'], external_scores[selected],
        )
        output['historical_external'][name] = external_report
        previous_predictions[f'{name}_labels'] = external_labels
        previous_predictions.update({f'{name}_{key}': value for key, value in external_scores.items()})
        print('Historical external:', name, {key: value['macro_f1'] for key, value in external_report['metrics'].items()}, flush=True)
    args.output_dir.mkdir(parents=True, exist_ok=False)
    np.savez_compressed(args.output_dir / 'predictions.npz', labels=labels,
                        record_ids=np.array([row['record_id'] for row in rows]), **scores, **previous_predictions)
    write_json(args.output_dir / 'report.json', output)
    print('Fresh holdout:', json.dumps({name: value['macro_f1'] for name, value in output['metrics'].items()}),
          'interval:', output['macro_f1_delta_95pct'], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    fit = modes.add_parser('train')
    for name in ('student-features', 'teacher-features', 'manifest', 'output-dir'):
        fit.add_argument(f'--{name}', required=True, type=Path)
    fit.add_argument('--epochs', type=int, default=30)
    check = modes.add_parser('verify')
    for name in ('training-dir', 'manifest', 'holdout-manifest', 'holdout-root', 'output-dir'):
        check.add_argument(f'--{name}', required=True, type=Path)
    check.add_argument('--historical-manifest', type=Path, action='append', default=[])
    for mode in (fit, check):
        mode.add_argument('--threads', type=int, default=4)
    args = parser.parse_args()
    if args.threads < 1 or (args.mode == 'train' and args.epochs < 1):
        parser.error('Positive threads and epochs required.')
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    if args.mode == 'train':
        train(args)
    else:
        verify(args)


if __name__ == '__main__':
    main()
