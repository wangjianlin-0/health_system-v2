"""Run the frozen four-class OpenECG readout with its evaluated input window."""
from functools import lru_cache
from hashlib import sha256
from importlib import metadata
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path

import numpy as np

from ai_model.inference.factory import OPENECG_FOUR_CLASS as MODEL_TYPE
from ai_model.inference.openecg_features import LABELS, features


MODEL_VERSION = 'openecg-codec-v6-fourclass-readout-v1'
PACKAGE_VERSION = '0.11.0'
CODEC_SHA256 = '4caf710737c4b9024b5b2b79b897af04c13f82f4f8e5f29b7dc4c8309e487a58'
READOUT_PATH = Path(__file__).resolve().parents[1] / 'models' / MODEL_TYPE / 'readout.npz'
READOUT_SHA256 = '2fd022f38f1362db927c2349b75630f763ee681c7bb35e2bc849a406e852b13d'
DISPLAY_LABELS = {
    'sinus': '窦性组',
    'avb': '房室传导阻滞组',
    'afib': '房颤组',
    'bbb': '束支传导阻滞组',
}
SAMPLE_RATE = 500
WINDOW_SECONDS = 10


def _codec_path():
    spec = find_spec('openecg')
    return Path(spec.origin).with_name('models') / 'codec_v6.pt' if spec and spec.origin else None


def _package_version():
    try:
        return metadata.version('openecg')
    except metadata.PackageNotFoundError:
        return None


@lru_cache(maxsize=1)
def _load_assets():
    codec_path = _codec_path()
    if (_package_version() != PACKAGE_VERSION or not codec_path or not codec_path.is_file()
            or find_spec('torch') is None):
        raise RuntimeError('OpenECG 四分类需要 openecg 0.11.0、codec_v6.pt 和 PyTorch。')
    try:
        codec_hash = sha256(codec_path.read_bytes()).hexdigest()
        readout = READOUT_PATH.read_bytes()
    except OSError as exc:
        raise RuntimeError('无法读取 OpenECG 四分类模型文件。') from exc
    if codec_hash != CODEC_SHA256 or sha256(readout).hexdigest() != READOUT_SHA256:
        raise RuntimeError('OpenECG 四分类模型文件校验失败。')
    with np.load(BytesIO(readout), allow_pickle=False) as saved:
        arrays = {key: saved[key] for key in ('mean', 'scale', 'coef', 'intercept', 'weight', 'class_bias')}
    shapes = {'mean': (128,), 'scale': (128,), 'coef': (4, 128),
              'intercept': (4,), 'weight': (), 'class_bias': (4,)}
    if (any(array.shape != shapes[key] or not np.isfinite(array).all() for key, array in arrays.items())
            or np.any(arrays['scale'] <= 0) or arrays['weight'].item() != 1):
        raise RuntimeError('OpenECG 四分类参数与已验证候选不一致。')
    return arrays


def model_manifest():
    codec_path = _codec_path()
    installed_version = _package_version()
    available = (READOUT_PATH.is_file() and codec_path is not None and codec_path.is_file()
                 and installed_version == PACKAGE_VERSION and find_spec('torch') is not None)
    return {
        'name': MODEL_VERSION, 'task': 'record_level_four_class',
        'status': 'configured' if available else 'unavailable',
        'backend': 'pytorch_cpu', 'package_version': installed_version,
        'classes': list(LABELS),
        'input': {'sample_rate_hz': SAMPLE_RATE, 'unit': 'mV', 'leads': 1,
                  'window_seconds': WINDOW_SECONDS, 'window_selection': 'center'},
        'asset': {'file_name': READOUT_PATH.name, 'sha256': READOUT_SHA256,
                  'codec_sha256': CODEC_SHA256},
        'limitations': ['中央窗口四分类研究候选', '类别分数未经概率校准'],
    }


class OpenEcgFourClassClassifier:
    version = MODEL_VERSION
    digest = READOUT_SHA256

    def _scores(self, window):
        params = _load_assets()
        embedding, _ = features(window[None, :])
        # StandardScaler preserves the float32 feature dtype after each operation.
        embedding -= params['mean']
        embedding /= params['scale']
        scores = (embedding @ params['coef'].T + params['intercept'])[0] + params['class_bias']
        return scores

    def predict(self, processed):
        result = {
            'model_version': self.version, 'task_type': 'record_level_four_class',
            'model_sha256': self.digest, 'classes': list(LABELS),
            'label': None, 'confidence': None,
        }
        if processed.get('sample_rate_hz') != SAMPLE_RATE or processed.get('unit') != 'mV':
            return {**result, 'status': 'model_unavailable',
                    'explanation': 'OpenECG 四分类需要 500 Hz 单导联原始 mV。'}
        size = SAMPLE_RATE * WINDOW_SECONDS
        waveform = processed.get('waveform_raw_mV', processed.get('waveform', []))
        if len(waveform) < size:
            return {**result, 'status': 'skipped_quality',
                    'explanation': '记录不足 10 秒，无法运行 OpenECG 四分类。'}
        start = (len(waveform) - size) // 2
        window = np.asarray(waveform[start:start + size], dtype=np.float32)
        if not np.isfinite(window).all() or np.ptp(window) < 1e-6:
            return {**result, 'status': 'skipped_quality',
                    'explanation': '中央 10 秒窗口没有可分类的有效心电信号。'}

        scores = self._scores(window)
        if not np.isfinite(scores).all():
            raise RuntimeError('OpenECG 四分类返回无效分数。')
        label = LABELS[int(scores.argmax())]
        scope = {
            'duration_seconds': len(waveform) / SAMPLE_RATE,
            'window_seconds': WINDOW_SECONDS,
            'start_sec': start / SAMPLE_RATE, 'end_sec': (start + size) / SAMPLE_RATE,
            'window_selection': 'center', 'full_record_covered': len(waveform) == size,
        }
        conduction = label in {'avb', 'bbb'}
        return {
            **result, 'status': 'classified', 'label': label, 'raw_label': label,
            'display_label': DISPLAY_LABELS[label],
            'class_scores': {key: float(score) for key, score in zip(LABELS, scores, strict=True)},
            'model_asset': {'package': 'openecg', 'package_version': PACKAGE_VERSION,
                            'backend': 'pytorch_cpu', 'sha256': self.digest,
                            'codec_sha256': CODEC_SHA256},
            'analysis_scope': scope,
            'rhythm': {'label': label},
            'rhythm_dimensions': {
                'rhythm': {'primary': 'unknown' if conduction else label,
                           'observed': [] if conduction else [label]},
                'conduction': {'flags': [label] if conduction else []},
            },
            'explanation': f'中央 10 秒四分类筛查结果为{DISPLAY_LABELS[label]}，供波形复核参考。',
        }


class BalancedDistilledClassifier(OpenEcgFourClassClassifier):
    version = 'openecg-v6-balanced-distill-phase5'
    digest = 'c63669e8c1ea939957b12e1668bfc786b864da9382078a99571f76784bc7dd58'

    @classmethod
    @lru_cache(maxsize=1)
    def _student(cls):
        from ai_model.inference.openecg_distilled import DistilledReadout
        path = READOUT_PATH.with_name('balanced_distill.pt')
        if sha256(path.read_bytes()).hexdigest() != cls.digest:
            raise RuntimeError('蒸馏权重校验失败')
        return DistilledReadout.load_checkpoint(path)

    def _scores(self, window):
        return self._student().score_windows(window[None, :])[0]
