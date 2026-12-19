"""Single-lead morphology and frozen distilled rhythm feature fusion."""
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfiltfilt
import torch
from torch import nn

from ai_model.inference.openecg_distilled import DistilledReadout, extract_student_features
from ai_model.inference.openecg_features import LABELS
from ai_model.inference.openecg_fourclass import CODEC_SHA256, READOUT_SHA256


FS = 500
WINDOW_SAMPLES = 5000
TEMPLATE_OFFSETS = np.arange(-80, 80, 2.5)
INTERVAL_FEATURES = (
    'qrs_count', 'qrs_ms_median', 'qrs_ms_iqr', 'qrs_ms_p90',
    'p_count', 'pr_ms_median', 'pr_ms_iqr', 'pr_pair_fraction',
    'qt_ms_median', 'qt_pair_fraction', 'rr_ms_median', 'rr_ms_iqr',
    'rr_rmssd_ms', 'rr_cv', 'qrs_positive_ratio', 'qrs_zero_crossings',
    'qrs_slope_ratio', 'qrs_energy_ratio', 'template_count', 'template_variability',
)
FEATURE_NAMES = INTERVAL_FEATURES + tuple(f'template_{i}' for i in range(len(TEMPLATE_OFFSETS)))
FILTER = butter(3, (0.5, 40), fs=FS, btype='bandpass', output='sos')


def _spans(mask, min_samples):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(start), int(end)) for start, end in edges.reshape(-1, 2)
            if end - start >= min_samples and start > 0 and end < len(mask)]


def _median(values):
    return float(np.median(values)) if len(values) else 0.0


def _iqr(values):
    return float(np.subtract(*np.percentile(values, [75, 25]))) if len(values) else 0.0


def morphology_features(signal, frame):
    """Derive segmentation intervals and a median, amplitude-normalized QRS template."""
    # Codec v6 frame labels: other=0, P=1, QRS=2, T=3.
    if signal.shape != (WINDOW_SAMPLES,) or frame.shape != signal.shape:
        raise ValueError('Expected aligned 500 Hz, ten-second waveform and frame labels.')
    if not np.isfinite(signal).all():
        raise ValueError('Non-finite ECG waveform.')
    x = sosfiltfilt(FILTER, signal.astype(np.float64))
    qrs = _spans(frame == 2, 15)
    p_waves = _spans(frame == 1, 10)
    t_waves = _spans(frame == 3, 15)
    widths, pr, qt, centers, templates = [], [], [], [], []
    ratios, crossings, slopes, energies = [], [], [], []
    for i, (start, end) in enumerate(qrs):
        widths.append(2 * (end - start))
        previous_end = qrs[i - 1][1] if i else 0
        next_start = qrs[i + 1][0] if i + 1 < len(qrs) else len(x)
        previous_p = [p for p in p_waves if previous_end <= p[0] < p[1] <= start
                      and start - p[0] <= 250]
        if previous_p:
            pr.append(2 * (start - previous_p[-1][0]))
        following_t = [t for t in t_waves if end <= t[0] < t[1] <= next_start
                       and t[1] - start <= 400]
        if following_t:
            qt.append(2 * (following_t[0][1] - start))
        center = (start + end) // 2
        baseline = np.median(x[max(0, start - 15):start])
        local = x[start:end] - baseline
        amplitude = max(float(np.max(np.abs(local))), 1e-6)
        normalized = local / amplitude
        centers.append(start + int(np.argmax(np.abs(local))))
        ratios.append(float(np.max(normalized)))
        crossings.append(np.count_nonzero(np.diff(np.signbit(normalized))))
        slopes.append(float(np.max(np.abs(np.diff(normalized)))))
        energies.append(float(np.mean(normalized ** 2)))
        locations = center + TEMPLATE_OFFSETS
        if locations[0] >= 0 and locations[-1] < len(x):
            templates.append((np.interp(locations, np.arange(len(x)), x) - baseline) / amplitude)

    rr = np.diff(centers) * 2.0
    if templates:
        templates = np.clip(templates, -3, 3)
        template = np.median(templates, axis=0)
        variability = float(np.median(np.abs(templates - template)))
    else:
        template = np.zeros(len(TEMPLATE_OFFSETS))
        variability = 0.0
    features = [
        len(qrs), _median(widths), _iqr(widths), float(np.percentile(widths, 90)) if widths else 0,
        len(p_waves), _median(pr), _iqr(pr), len(pr) / max(1, len(qrs)),
        _median(qt), len(qt) / max(1, len(qrs)), _median(rr), _iqr(rr),
        float(np.sqrt(np.mean(np.diff(rr) ** 2))) if len(rr) >= 2 else 0,
        float(np.std(rr) / max(1, np.mean(rr))) if len(rr) else 0,
        _median(ratios), _median(crossings), _median(slopes), _median(energies),
        len(templates), variability,
    ]
    return np.concatenate((features, template)).astype(np.float32)


def extract_window_features(signals, batch_size=12):
    signals = np.asarray(signals, dtype=np.float32)
    if signals.ndim != 2 or signals.shape[1] != WINDOW_SAMPLES or not len(signals):
        raise ValueError('Expected a nonempty array of ten-second, 500 Hz ECG windows.')
    if not np.isfinite(signals).all():
        raise ValueError('Non-finite ECG waveform.')
    embedding, statistics, _, frames = extract_student_features(
        signals, batch_size=batch_size, include_frames=True,
    )
    morphology = np.stack([morphology_features(signal, frame)
                           for signal, frame in zip(signals, frames, strict=True)])
    return embedding, statistics, morphology


class MorphologyReadout(nn.Module):
    """Train a morphology correction to the frozen phase-five class logits."""

    def __init__(self, rhythm, feature_count, morphology_only=False):
        super().__init__()
        self.rhythm = rhythm.requires_grad_(False).eval()
        self.feature_count = feature_count
        self.morphology_only = morphology_only
        self.register_buffer('mean', torch.zeros(feature_count))
        self.register_buffer('scale', torch.ones(feature_count))
        self.morphology = nn.Sequential(nn.Linear(feature_count, 24), nn.ReLU(), nn.Dropout(0.2))
        self.fusion = nn.Sequential(
            nn.Linear(24 if morphology_only else 152, 24), nn.ReLU(), nn.Dropout(0.2),
            nn.Linear(24, len(LABELS)),
        )
        if not morphology_only:
            nn.init.zeros_(self.fusion[-1].weight)
            nn.init.zeros_(self.fusion[-1].bias)

    def set_scaler(self, features):
        values = features[:, :self.feature_count]
        self.mean.copy_(values.mean(dim=0))
        self.scale.copy_(values.std(dim=0, correction=0).clamp_min(1e-4))

    def forward(self, embedding, statistics, morphology):
        base, rhythm_features = self.rhythm(embedding, statistics)
        inputs = (morphology[:, :self.feature_count] - self.mean) / self.scale
        local = self.morphology(inputs.clamp(-6, 6))
        if self.morphology_only:
            return self.fusion(local)
        correction = self.fusion(torch.cat((rhythm_features.clamp(-6, 6), local), dim=1))
        return base + correction

    def score_windows(self, signals, batch_size=12):
        self.eval()
        with torch.inference_mode():
            features = extract_window_features(signals, batch_size=batch_size)
            return self(*[torch.from_numpy(values) for values in features]).cpu().numpy()

    def save_checkpoint(self, path):
        torch.save({
            'state_dict': self.state_dict(), 'rank': self.rhythm.rank, 'alpha': self.rhythm.alpha,
            'feature_names': FEATURE_NAMES[:self.feature_count], 'morphology_only': self.morphology_only,
            'codec_sha256': CODEC_SHA256, 'readout_sha256': READOUT_SHA256, 'labels': list(LABELS),
        }, Path(path))

    @classmethod
    def load_checkpoint(cls, path):
        checkpoint = torch.load(path, map_location='cpu', weights_only=True)
        features = tuple(checkpoint['feature_names'])
        if (checkpoint['codec_sha256'] != CODEC_SHA256 or checkpoint['readout_sha256'] != READOUT_SHA256
                or tuple(checkpoint['labels']) != LABELS or features not in (FEATURE_NAMES, INTERVAL_FEATURES)):
            raise ValueError('Morphology checkpoint does not match the pinned base or feature contract.')
        rhythm = DistilledReadout(checkpoint['rank'], checkpoint['alpha'])
        model = cls(rhythm, len(features), checkpoint['morphology_only'])
        model.load_state_dict(checkpoint['state_dict'])
        return model.eval()
