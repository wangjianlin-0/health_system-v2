"""Low-rank adaptation of the four-class codec's final feature convolution."""
from copy import deepcopy
from pathlib import Path

import numpy as np
import torch
from torch import nn

from ai_model.inference.openecg_features import LABELS, _CODEC_LOCK
from ai_model.inference.openecg_fourclass import CODEC_SHA256, READOUT_SHA256, _load_assets


def _normalise(signals):
    import openecg

    return torch.from_numpy(np.stack([openecg.rank_normalize(signal) for signal in signals]).astype(np.float32))


def _convolution_statistics(activations):
    # Final refinement convolution has kernel=5, padding=2, stride=1.
    # Averaging its output is exactly linear in these five offset means.
    samples = activations.shape[-1]
    statistics = []
    for offset in range(-2, 3):
        if offset < 0:
            shifted = activations[..., :samples + offset]
        elif offset > 0:
            shifted = activations[..., offset:]
        else:
            shifted = activations
        statistics.append(shifted.sum(dim=-1) / samples)
    return torch.stack(statistics, dim=-1).flatten(1)


def extract_student_features(signals, batch_size=16, include_frames=False):
    import openecg

    embeddings, statistics, original_scores, frames = [], [], [], []

    def capture_embedding(_module, inputs):
        embeddings.append(inputs[0].mean(dim=1).cpu().numpy())

    def capture_convolution(_module, inputs):
        statistics.append(_convolution_statistics(inputs[0]).cpu().numpy())

    with _CODEC_LOCK:
        codec = openecg.load_codec().eval()
        convolution = codec.refine[2]
        if (tuple(convolution.weight.shape) != (128, 128, 5)
                or convolution.padding != (2,) or convolution.stride != (1,)
                or convolution.dilation != (1,) or convolution.groups != 1):
            raise ValueError('Unexpected codec refinement convolution.')
        first = codec.rhythm_sample.register_forward_pre_hook(capture_embedding)
        second = convolution.register_forward_pre_hook(capture_convolution)
        try:
            with torch.inference_mode():
                for start in range(0, len(signals), batch_size):
                    batch = _normalise(signals[start:start + batch_size])
                    outputs = codec(batch, torch.zeros(len(batch), dtype=torch.long))
                    original = outputs[-1]
                    original_scores.append(original.mean(dim=1)[:, [0, 1, 3, 4]].cpu().numpy())
                    if include_frames:
                        frames.append(outputs[0].argmax(dim=-1).cpu().numpy().astype(np.uint8))
        finally:
            first.remove()
            second.remove()
    result = np.concatenate(embeddings), np.concatenate(statistics), np.concatenate(original_scores)
    return (*result, np.concatenate(frames)) if include_frames else result


class DistilledReadout(nn.Module):
    """A rank-r update to actual encoder weights, trained with cached exact statistics."""

    def __init__(self, rank=4, alpha=4):
        super().__init__()
        self.rank = rank
        self.alpha = alpha
        self.down = nn.Linear(128 * 5, rank, bias=False)
        self.up = nn.Linear(rank, 128, bias=False)
        nn.init.normal_(self.down.weight, std=0.01)
        nn.init.zeros_(self.up.weight)
        self.head = nn.Linear(128, len(LABELS))
        base = _load_assets()
        self.register_buffer('mean', torch.from_numpy(base['mean']).float())
        self.register_buffer('scale', torch.from_numpy(base['scale']).float())
        with torch.no_grad():
            self.head.weight.copy_(torch.from_numpy(base['coef']).float())
            self.head.bias.copy_(torch.from_numpy(base['intercept'] + base['class_bias']).float())

    def forward(self, embedding, convolution_statistics):
        delta = self.up(self.down(convolution_statistics)) * (self.alpha / self.rank)
        standardized = (embedding + delta - self.mean) / self.scale
        return self.head(standardized), standardized

    def merged_delta(self):
        return (self.up.weight @ self.down.weight).reshape(128, 128, 5) * (self.alpha / self.rank)

    def score_windows(self, signals, batch_size=8):
        """Run only the actual single-lead codec with its merged weights and new head."""
        import openecg

        with _CODEC_LOCK:
            codec = deepcopy(openecg.load_codec()).eval()
        with torch.no_grad():
            codec.refine[2].weight.add_(self.merged_delta().detach().cpu())
        pooled = []
        scores = []

        def capture(_module, inputs):
            pooled.append(inputs[0].mean(dim=1))

        hook = codec.rhythm_sample.register_forward_pre_hook(capture)
        try:
            with torch.inference_mode():
                for start in range(0, len(signals), batch_size):
                    batch = _normalise(signals[start:start + batch_size])
                    codec(batch, torch.zeros(len(batch), dtype=torch.long))
                    scores.append(self.head((pooled.pop() - self.mean) / self.scale).cpu().numpy())
        finally:
            hook.remove()
        return np.concatenate(scores)

    def save_checkpoint(self, path):
        torch.save({
            'state_dict': self.state_dict(), 'rank': self.rank, 'alpha': self.alpha,
            'codec_sha256': CODEC_SHA256, 'readout_sha256': READOUT_SHA256, 'labels': list(LABELS),
        }, Path(path))

    @classmethod
    def load_checkpoint(cls, path):
        checkpoint = torch.load(path, map_location='cpu', weights_only=True)
        if (checkpoint['codec_sha256'] != CODEC_SHA256 or checkpoint['readout_sha256'] != READOUT_SHA256
                or tuple(checkpoint['labels']) != LABELS):
            raise ValueError('Distilled checkpoint does not match the pinned four-class base.')
        model = cls(checkpoint['rank'], checkpoint['alpha'])
        model.load_state_dict(checkpoint['state_dict'])
        return model.eval()
