"""Freeze a four-class sample of public PhysioNet Challenge ECGs before inference."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import random
import re
import time
from urllib.error import URLError
from urllib.request import Request, urlopen


BASE_URL = 'https://physionet.org/files/challenge-2021/1.0.3/training'
SOURCE = 'https://physionet.org/content/challenge-2021/1.0.3/'
COLLECTIONS = {
    'georgia': ('Georgia G12EC', 'E', 10),
    'chapman_shaoxing': ('Chapman-Shaoxing', 'JS', 8),
}
SINUS = {'426783006', '426177001', '427084000'}
TARGETS = ({'270492004'}, {'164889003'}, {'164909002', '733534002', '59118001', '713427006'})
OUTSIDE_TASK = {'164890007', '10370003', '713426002', '6374002'}


def fetch(url):
    request = Request(url, headers={'User-Agent': 'health-system-v2-ecg-research/1.0'})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=25) as response:
                return response.read()
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def label_for(header):
    first_line = header.splitlines()[0].split()
    if len(first_line) < 4 or first_line[2] != '500' or int(first_line[3]) < 5000:
        return None
    match = re.search(r'^#\s*Dx\s*:\s*([^\r\n]+)', header, re.MULTILINE)
    if match is None:
        return None
    codes = {code.strip() for code in match[1].split(',')}
    if codes & OUTSIDE_TASK:
        return None
    labels = [index for index, target in enumerate(TARGETS, 1) if target & codes]
    if len(labels) == 1:
        return labels[0]
    if not labels and SINUS & codes:
        return 0
    return None


def prepare(output, per_class, seed, collection='georgia', start_group=1, workers=14, excluded=()):
    path = output / 'manifest.json'
    if path.exists():
        raise FileExistsError(path)
    records = output / 'records'
    records.mkdir(parents=True, exist_ok=True)
    randomizer = random.Random(seed)
    groups = [[] for _ in range(4)]
    dataset, prefix, max_groups = COLLECTIONS[collection]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for group_number in range(start_group, max_groups + 1):
            base = f'{BASE_URL}/{collection}/g{group_number}'
            directory = fetch(f'{base}/').decode('utf-8')
            record_ids = sorted(set(re.findall(rf'href="({prefix}\d+)\.hea"', directory)) - set(excluded))
            randomizer.shuffle(record_ids)
            for start in range(0, len(record_ids), 75):
                batch = record_ids[start:start + 75]
                headers = pool.map(lambda record: fetch(f'{base}/{record}.hea'), batch)
                for record, content in zip(batch, headers, strict=True):
                    label = label_for(content.decode('utf-8'))
                    if label is None or len(groups[label]) >= per_class:
                        continue
                    groups[label].append((record, base, content))
                print('Eligible rows by class:', [len(group) for group in groups], flush=True)
                if all(len(group) == per_class for group in groups):
                    break
            if all(len(group) == per_class for group in groups):
                break
        if any(len(group) != per_class for group in groups):
            raise RuntimeError(f'Insufficient eligible records for {dataset}.')
        selected = sorted((label, rec, base, header) for label, group in enumerate(groups)
                          for rec, base, header in group)
        matrices = pool.map(lambda item: fetch(f'{item[2]}/{item[1]}.mat'), selected)
        rows = []
        for (label, record, base, header), signal in zip(selected, matrices, strict=True):
            (records / f'{record}.hea').write_bytes(header)
            (records / f'{record}.mat').write_bytes(signal)
            rows.append({
                'record_id': record, 'record_path': record, 'label': label,
                'header_url': f'{base}/{record}.hea',
                'header_sha256': sha256(header).hexdigest(), 'signal_sha256': sha256(signal).hexdigest(),
            })
    manifest = {
        'source': {'dataset': dataset, 'release': 'PhysioNet Challenge 2021 v1.0.3',
                   'url': SOURCE, 'group': f'public {dataset} training files', 'patient_ids_available': False},
        'partition': 'unseen_external_test', 'seed': seed, 'records': rows,
    }
    staged = path.with_suffix('.pending')
    with staged.open('x', encoding='utf-8') as stream:
        json.dump(manifest, stream, indent=2)
        stream.write('\n')
    staged.rename(path)
    print(f'Wrote {len(rows)} records to {path}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--per-class', type=int, default=30)
    parser.add_argument('--seed', type=int, default=20261129)
    parser.add_argument('--collection', choices=COLLECTIONS, default='georgia')
    parser.add_argument('--start-group', type=int, default=1)
    parser.add_argument('--workers', type=int, default=14)
    parser.add_argument('--exclude-manifest', type=Path, action='append', default=[])
    args = parser.parse_args()
    if (args.per_class < 1 or args.workers < 1
            or not 1 <= args.start_group <= COLLECTIONS[args.collection][2]):
        parser.error('Positive sample size, workers and a valid start group required.')
    excluded = set()
    for path in args.exclude_manifest:
        excluded.update(row['record_id'] for row in json.loads(path.read_text())['records'])
    prepare(args.output_dir, args.per_class, args.seed, args.collection,
            args.start_group, args.workers, excluded)


if __name__ == '__main__':
    main()
