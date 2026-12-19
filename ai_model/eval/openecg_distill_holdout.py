"""Freeze new PTB-XL patients for the fourth-round experiment."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
import json
from pathlib import Path
import random
import time

from ai_model.eval.ptbxl_patient_eval import download_ptbxl_records


SOURCE = 'https://physionet.org/files/ptb-xl/1.0.3'
MIRROR = 'https://physionet-open.s3.amazonaws.com/ptb-xl/1.0.3'


def patient_id(value):
    return str(value).removesuffix('.0')


def previously_used(runtime, metadata):
    patients = set()
    by_record = {row['ecg_id']: patient_id(row['patient_id']) for row in metadata}
    for path in (runtime / 'openecg_training').rglob('*manifest.json'):
        document = json.loads(path.read_text(encoding='utf-8-sig'))
        rows = document if isinstance(document, list) else document.get('records', [])
        patients.update(patient_id(row['patient_id']) for row in rows if 'patient_id' in row)
    for path in runtime.rglob('ptbxl_predictions.json'):
        if 'ai-branch' in path.parts:
            continue
        document = json.loads(path.read_text(encoding='utf-8-sig'))
        rows = document if isinstance(document, list) else document.get('predictions', [])
        for row in rows:
            patients.add(patient_id(row.get('patient_id', '')))
            record = str(row.get('record_id', ''))
            if record in by_record:
                patients.add(by_record[record])
    return patients


def four_class_label(row):
    codes = set(ast.literal_eval(row['scp_codes']))
    groups = ({'1AVB'}, {'AFIB'}, {'CLBBB', 'CRBBB'})
    labels = [i for i, group in enumerate(groups, 1) if codes & group]
    if len(labels) == 1:
        return labels[0]
    if not labels and 'NORM' in codes:
        return 0
    return None


def fetch_record(row, root):
    for attempt, source in enumerate((SOURCE, SOURCE, MIRROR, MIRROR)):
        try:
            return download_ptbxl_records([row], root, source)
        except (RuntimeError, OSError):
            if attempt == 3:
                raise
            time.sleep(1 + attempt)


def prepare(metadata_path, runtime, output, per_class, seed):
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = output / 'holdout_manifest.json'
    if manifest_path.exists():
        raise FileExistsError(manifest_path)
    with metadata_path.open(encoding='utf-8-sig') as stream:
        metadata = list(csv.DictReader(stream))
    excluded = previously_used(runtime, metadata)
    pools = [dict() for _ in range(4)]
    # Keep this new patient-disjoint sample from folds 1–8; the earlier fold10 sample
    # exhausted the known unused AFIB pool. No sample has been used for model selection here.
    for row in metadata:
        patient = patient_id(row['patient_id'])
        if patient in excluded or int(row['strat_fold']) > 8:
            continue
        label = four_class_label(row)
        if label is not None:
            pools[label].setdefault(patient, {
                'record_id': row['ecg_id'], 'patient_id': patient,
                'record_path': row['filename_hr'], 'fold': int(row['strat_fold']),
                'label': label, 'split': 'test',
            })
    generator = random.Random(seed)
    selected = []
    for label in (1, 2, 3, 0):
        for patient in generator.sample(sorted(set(pools[label]) - excluded), per_class):
            selected.append(pools[label][patient])
            excluded.add(patient)
    selected.sort(key=lambda row: (row['label'], int(row['record_id'])))
    print('Frozen selection by class:', [sum(row['label'] == i for row in selected) for i in range(4)], flush=True)
    data_root = output / 'records'
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda row: fetch_record(row, data_root), selected))
    for row in selected:
        record = data_root / row['record_path']
        row['header_sha256'] = sha256(record.with_suffix('.hea').read_bytes()).hexdigest()
        row['signal_sha256'] = sha256(record.with_suffix('.dat').read_bytes()).hexdigest()
    pending = output / 'holdout_manifest.pending'
    with pending.open('x', encoding='utf-8') as stream:
        json.dump(selected, stream, indent=2)
    pending.rename(manifest_path)
    print('Held-out patients:', len(selected), 'downloaded files:', sum(r['downloaded_files'] for r in results), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--metadata', type=Path, required=True)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--per-class', type=int, default=40)
    parser.add_argument('--seed', type=int, default=20261217)
    args = parser.parse_args()
    if args.per_class < 1:
        parser.error('Positive class sample size required.')
    prepare(args.metadata, args.runtime, args.output_dir, args.per_class, args.seed)


if __name__ == '__main__':
    main()
