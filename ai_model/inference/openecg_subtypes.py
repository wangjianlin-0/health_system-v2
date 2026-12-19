"""Four-class ECG readout with auxiliary left/right bundle-branch supervision."""
from pathlib import Path

import numpy as np
import torch
from torch import nn

from ai_model.inference.openecg_distilled import DistilledReadout
from ai_model.inference.openecg_features import LABELS
from ai_model.inference.openecg_fourclass import CODEC_SHA256, READOUT_SHA256
from ai_model.inference.openecg_morphology import (
    FEATURE_NAMES, INTERVAL_FEATURES, MorphologyReadout, extract_window_features,
)


SUBTYPES = ('lbbb', 'rbbb')


class SubtypeReadout(nn.Module):
    """Learn a shared four-class residual and two auxiliary subtype logits."""

    def __init__(self, base, feature_count):
        super().__init__()
        self.base = base.requires_grad_(False).eval()
        self.feature_count = feature_count
        self.register_buffer('mean', torch.zeros(feature_count))
        self.register_buffer('scale', torch.ones(feature_count))
        self.local = nn.Sequential(nn.Linear(feature_count, 24), nn.LayerNorm(24), nn.GELU())
        self.shared = nn.Sequential(
            nn.Linear(128 + 24, 48), nn.LayerNorm(48), nn.GELU(),
            nn.Dropout(0.2), nn.Linear(48, 32), nn.LayerNorm(32), nn.GELU(),
        )
        self.classifier = nn.Linear(32, len(LABELS))
        self.subtypes = nn.Linear(32, len(SUBTYPES))
        nn.init.zeros_(self.classifier.weight)
        nn.init.zeros_(self.classifier.bias)

    def train(self, mode=True):
        super().train(mode)
        self.base.eval()
        return self

    def set_scaler(self, morphology):
        values = morphology[:, :self.feature_count]
        self.mean.copy_(values.mean(0))
        self.scale.copy_(values.std(0, correction=0).clamp_min(1e-4))

    def forward(self, embedding, statistics, morphology):
        base_scores = self.base(embedding, statistics, morphology)
        _, rhythm = self.base.rhythm(embedding, statistics)
        standardized = (morphology[:, :self.feature_count] - self.mean) / self.scale
        local = self.local(standardized.clamp(-6, 6))
        representation = self.shared(torch.cat((rhythm.clamp(-6, 6), local), dim=1))
        return base_scores + self.classifier(representation), self.subtypes(representation), representation

    def score_windows(self, signals, batch_size=12):
        self.eval()
        with torch.inference_mode():
            features = extract_window_features(signals, batch_size=batch_size)
            return self(*[torch.from_numpy(array) for array in features])[0].cpu().numpy()

    def save_checkpoint(self, path):
        torch.save({
            'state_dict': self.state_dict(),
            'rank': self.base.rhythm.rank, 'alpha': self.base.rhythm.alpha,
            'feature_names': FEATURE_NAMES[:self.feature_count],
            'base_feature_names': FEATURE_NAMES[:self.base.feature_count],
            'codec_sha256': CODEC_SHA256, 'readout_sha256': READOUT_SHA256,
            'labels': LABELS, 'subtypes': SUBTYPES,
        }, Path(path))

    @classmethod
    def load_checkpoint(cls, path):
        checkpoint = torch.load(path, map_location='cpu', weights_only=True)
        features = tuple(checkpoint['feature_names'])
        if (checkpoint['codec_sha256'] != CODEC_SHA256 or checkpoint['readout_sha256'] != READOUT_SHA256
                or tuple(checkpoint['labels']) != LABELS or tuple(checkpoint['subtypes']) != SUBTYPES
                or features not in (FEATURE_NAMES, INTERVAL_FEATURES)
                or tuple(checkpoint['base_feature_names']) != INTERVAL_FEATURES):
            raise ValueError('Subtype checkpoint feature contract or base fingerprint mismatch.')
        rhythm = DistilledReadout(checkpoint['rank'], checkpoint['alpha'])
        model = cls(MorphologyReadout(rhythm, len(INTERVAL_FEATURES)), len(features))
        model.load_state_dict(checkpoint['state_dict'])
        return model.eval()
