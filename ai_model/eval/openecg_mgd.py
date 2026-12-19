"""Phase 8: masked reconstruction of paired ECGFounder features during LoRA tuning."""
import argparse
from copy import deepcopy
import json

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from ai_model.eval.openecg_distill_features import load_founder, founder_preprocess, paired_waveforms, FOUNDER_SHA256
from ai_model.eval.openecg_subtype_training import (
    ROOT, PHASE6, PHASE7, PRIOR_EXTERNAL, FRESH_EXTERNAL, FEATURE_KEYS, DOMAINS,
    digest, write_json, model_scores, rank_validation, extract_batches, external_subtypes,
    metrics, paired_interval, subtype_metrics, SubtypeReadout,
)

OUT = ROOT / 'phase8_mgd'
DEV = PHASE7 / 'development/features.npz'
BASE = PHASE7 / 'training/interval_multitask.pt'
CACHE = OUT / 'teacher.npz'
SEED = 20261220
TRIALS = {'control': (0, 0), 'unmasked': (0, .1), 'A': (.2, .1), 'B': (.4, .1), 'C': (.6, .1),
          'D': (.4, .3), 'E': (.4, .5)}


def prepare():
    if CACHE.exists():
        raise FileExistsError(CACHE)
    OUT.mkdir(parents=True, exist_ok=True)
    with np.load(DEV) as dev, np.load(PHASE6 / 'development/features.npz') as old:
        ids = dev['record_ids']
        labels = dev['labels']
        parts = [old['teacher']]
        sources = [old['record_ids']]
        truths = [old['labels']]
        for key in FEATURE_KEYS:
            np.testing.assert_array_equal(dev[key][:len(parts[0])], old[key])
    founder = load_founder(ROOT / 'phase4_distill/ecgfounder')
    with torch.inference_mode():
        for manifest in (*PRIOR_EXTERNAL, *FRESH_EXTERNAL):
            rows = json.loads(manifest.read_text())['records']
            sources.append([row['record_id'] for row in rows])
            truths.append([row['label'] for row in rows])
            waves = paired_waveforms(rows, manifest.parent / 'records')
            for start in range(0, len(rows), 12):
                batch = np.stack([founder_preprocess(wave) for wave in waves[start:start + 12]])
                parts.append(founder(torch.from_numpy(batch))[1].numpy())
            print('Teacher ready', manifest, flush=True)
    np.testing.assert_array_equal(ids, np.concatenate(sources))
    np.testing.assert_array_equal(labels, np.concatenate(truths))
    teacher = np.concatenate(parts)
    if teacher.shape != (len(ids), 1024) or not np.isfinite(teacher).all():
        raise ValueError('Invalid teacher embedding')
    pending = CACHE.with_suffix('.pending.npz')
    np.savez_compressed(pending, teacher=teacher, ids=ids, source=digest(DEV), founder=FOUNDER_SHA256)
    pending.rename(CACHE)


def reconstruct(student, generator, rate, rng):
    keep = torch.rand(student.shape, generator=rng) >= rate
    return generator(student * keep)


def fit(name, rate, weight, data, teacher, output, shared):
    torch.manual_seed(SEED)
    sampler = np.random.default_rng(SEED)
    masks = torch.Generator().manual_seed(SEED + 1)
    model = SubtypeReadout.load_checkpoint(BASE)
    rhythm = model.base.rhythm
    adapter = [] if shared else [rhythm.down.weight, rhythm.up.weight]
    head = [p for p in model.parameters() if p.requires_grad]
    for parameter in adapter:
        parameter.requires_grad_(True)
    generator = nn.Sequential(nn.Linear(32 if shared else 128, 128), nn.GELU(), nn.Linear(128, 1024))
    optimizer = torch.optim.AdamW([
        {'params': adapter, 'lr': 1e-4}, {'params': head, 'lr': 3e-4},
        {'params': generator.parameters(), 'lr': 1e-3},
    ], weight_decay=.001)
    train = data['train']
    domains, labels, subtypes = (data[key] for key in ('domains', 'labels', 'subtypes'))
    groups = [np.flatnonzero(train & (domains == d) & (labels == c))
              for d in range(3) for c in range(4)]
    features = tuple(data[key] for key in FEATURE_KEYS)
    validation = tuple(x[~train] for x in features)
    tensors = tuple(torch.from_numpy(x) for x in features)
    targets = torch.from_numpy(labels).long()
    auxiliary = torch.from_numpy((subtypes[:, None] & [1, 2]) > 0).float()
    anchor = torch.from_numpy(model_scores(model, features))
    best = None
    history = []
    for epoch in range(1, 31):
        model.train()
        losses = []
        for _ in range(int(np.ceil(train.sum() / 48))):
            idx = sampler.permutation(np.concatenate([sampler.choice(g, 4) for g in groups]))
            batch = [x[idx] for x in tensors]
            scores, subtype_logits, hidden = model(*batch)
            bbb = targets[idx] == 3
            ce = F.cross_entropy(scores, targets[idx])
            kd = F.kl_div(F.log_softmax(scores / 3, dim=1), F.softmax(anchor[idx] / 3, dim=1),
                          reduction='batchmean') * 9
            loss = .9 * ce + .1 * kd + .25 * F.binary_cross_entropy_with_logits(
                subtype_logits[bbb], auxiliary[idx][bbb])
            if weight:
                # The masked path updates the same LoRA weights used by clean classification.
                student = hidden if shared else rhythm(*batch[:2])[1]
                recovered = reconstruct(student, generator, rate, masks)
                loss = loss + weight * F.mse_loss(recovered, teacher[idx])
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
            losses.append(loss.item())
        if not np.isfinite(losses).all():
            raise ValueError(name)
        prediction = model_scores(model, validation)
        rank, report, subgroup = rank_validation(labels[~train], subtypes[~train], domains[~train], prediction)
        history.append(dict(epoch=epoch, loss=float(np.mean(losses)), rank=rank))
        if best is None or rank > best['rank']:
            best = dict(epoch=epoch, rank=rank, validation=report, subtypes=subgroup)
            state = deepcopy(model.state_dict())
    model.load_state_dict(state)
    path = output / f'{name}.pt'
    model.save_checkpoint(path)
    print(name, best['epoch'], best['rank'], flush=True)
    return dict(**best, mask=rate, weight=weight, sha256=digest(path), history=history)


def train_models(shared=False):
    prior = json.loads((PHASE7 / 'training/training_report.json').read_text())
    if digest(BASE) != prior['variants']['interval_multitask']['sha256'] or digest(DEV) != prior['development_sha256']:
        raise ValueError('Changed phase-seven inputs')
    with np.load(DEV) as archive, np.load(CACHE) as cache:
        data = dict(archive)
        np.testing.assert_array_equal(cache['ids'], data['record_ids'])
        if cache['source'].item() != digest(DEV) or cache['founder'].item() != FOUNDER_SHA256:
            raise ValueError('Changed paired features')
        targets = torch.from_numpy(cache['teacher']).float()
    subset = targets[data['train']]
    targets = (targets - subset.mean(0)) / subset.std(0, correction=0).clamp_min(1e-4)
    output = OUT / ('shared' if shared else 'training')
    output.mkdir()
    variants = {name: fit(name, rate, weight, data, targets, output, shared)
                for name, (rate, weight) in TRIALS.items()}
    selected = max((key for key in variants if variants[key]['mask']), key=lambda k: variants[k]['rank'])
    write_json(output / 'training_report.json', dict(selected=selected, variants=variants, seed=SEED,
               base=digest(BASE), development=digest(DEV), teacher=digest(CACHE),
               selection='Mean validation domain Macro-F1, worst domain, RBBB recall. A-E only.'))
    print('Locked', selected)



def verify():
    models = {'phase7': SubtypeReadout.load_checkpoint(BASE)}
    locks, ranks = {}, {}
    for branch in ('training', 'shared'):
        lock = OUT / branch / 'training_report.json'
        training = json.loads(lock.read_text())
        locks[branch] = digest(lock)
        if (training['base'] != digest(BASE) or training['development'] != digest(DEV)
                or training['teacher'] != digest(CACHE)):
            raise ValueError('Changed baseline or development cohort')
        for name, trial in training['variants'].items():
            path = lock.parent / f'{name}.pt'
            if digest(path) != trial['sha256']:
                raise ValueError('Changed candidate')
            models[f'{branch}_{name}'] = SubtypeReadout.load_checkpoint(path)
        ranks[branch] = training['variants'][training['selected']]['rank']
    branch = max(ranks, key=ranks.get)
    winner = json.loads((OUT / branch / 'training_report.json').read_text())['selected']
    selected = f'{branch}_{winner}'
    with np.load(DEV) as data:
        seen = set(data['record_ids'])
    cohorts = {}
    predictions = {}
    noisy_scores = {}
    rng = np.random.default_rng(SEED)
    for domain, folder in enumerate(('georgia', 'chapman'), 1):
        manifest = OUT / folder / 'manifest.json'
        document = json.loads(manifest.read_text())
        rows = document['records']
        ids = [row['record_id'] for row in rows]
        labels = np.array([row['label'] for row in rows])
        if (document['source']['dataset'] != DOMAINS[domain] or seen.intersection(ids)
                or len(ids) != len(set(ids)) or np.bincount(labels).tolist() != [30] * 4
                or any(row['record_id'] != row['record_path'] for row in rows)):
            raise ValueError('Overlapping or invalid external records')
        seen.update(ids)
        subtypes = external_subtypes(rows, manifest)
        signals = paired_waveforms(rows, manifest.parent / 'records', all_leads=False)
        features = extract_batches(signals)
        scores = {key: model_scores(model, features) for key, model in models.items()}
        # Paired stress test on identical windows at a nominal 12 dB signal-to-noise ratio.
        noise = rng.standard_normal(signals.shape).astype(np.float32)
        scale = signals.std(axis=1, keepdims=True) * 10 ** (-12 / 20)
        noisy = extract_batches(signals + noise * scale)
        for key in ('phase7', f'{branch}_control', f'{branch}_unmasked', selected):
            noisy_scores.setdefault(key, []).append(model_scores(models[key], noisy))
        indices = np.arange(0, len(rows), 10)
        direct = models[selected].score_windows(signals[indices])
        np.testing.assert_allclose(direct, scores[selected][indices], atol=2e-4)
        np.testing.assert_array_equal(direct.argmax(1), scores[selected][indices].argmax(1))
        cohorts[folder] = dict(manifest=digest(manifest), parity=len(indices),
                               metrics={k: metrics(labels, v) for k, v in scores.items()})
        for key, array in dict(scores, labels=labels, subtypes=subtypes, ids=np.array(ids)).items():
            predictions.setdefault(key, []).append(array)
    pooled = {k: np.concatenate(v) for k, v in predictions.items()}
    labels = pooled['labels']
    results = {k: metrics(labels, pooled[k]) for k in models}
    stress = {}
    for key, parts in noisy_scores.items():
        pooled[f'noisy_{key}'] = np.concatenate(parts)
        stress[key] = metrics(labels, pooled[f'noisy_{key}'])
    subgroup = {k: subtype_metrics(labels, pooled['subtypes'], pooled[k]) for k in models}
    intervals = {k: paired_interval(labels, pooled[k], pooled[selected])
                 for k in ('phase7', f'{branch}_control', f'{branch}_unmasked')}
    output = OUT / 'results'
    output.mkdir()
    np.savez_compressed(output / 'predictions.npz', **pooled)
    write_json(output / 'report.json', dict(selected=selected, training=locks, cohorts=cohorts,
               metrics=results, subtypes=subgroup, macro_f1_delta_95pct=intervals,
               white_noise_12db=stress))
    print(selected, intervals)



if __name__ == '__main__':
    torch.set_num_threads(4)
    torch.set_num_interop_threads(1)
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['cache', 'train', 'shared', 'verify'])
    mode = parser.parse_args().mode
    if mode == 'cache':
        prepare()
    elif mode in ('train', 'shared'):
        train_models(mode == 'shared')
    else:
        verify()
