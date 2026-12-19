"""Extract codec-v6 rhythm features shared by training and local inference."""
from threading import Lock

import numpy as np


LABELS = ('sinus', 'avb', 'afib', 'bbb')
HEAD_INDEX = (0, 1, 3, 4)
_CODEC_LOCK = Lock()


def features(signals, temporal_stats=False, exclude_padding=False):
    import openecg
    import torch

    embeddings = []
    logits = []
    mask = None

    def pool(activations):
        if mask is None:
            return activations.mean(dim=1)
        return (activations * mask).sum(dim=1) / mask.sum(dim=1)

    def pool_input(_module, inputs):
        activations = inputs[0]
        pooled = pool(activations)
        if temporal_stats:
            if mask is None:
                spread = activations.std(dim=1, correction=0)
                peak = activations.amax(dim=1)
            else:
                spread = pool((activations - pooled[:, None]).square()).sqrt()
                peak = activations.masked_fill(~mask, -torch.inf).amax(dim=1)
            pooled = torch.cat((pooled, spread, peak), dim=1)
        embeddings.append(pooled.cpu().numpy())

    # OpenECG caches the codec. Keep hooks from concurrent requests isolated.
    with _CODEC_LOCK:
        model = openecg.load_codec()
        handle = model.rhythm_sample.register_forward_pre_hook(pool_input)
        try:
            with torch.inference_mode():
                for start in range(0, len(signals), 16):
                    batch = signals[start:start + 16]
                    if exclude_padding:
                        nonzero = np.asarray(batch) != 0
                        observed = np.maximum.accumulate(nonzero, axis=1) & np.maximum.accumulate(
                            nonzero[:, ::-1], axis=1)[:, ::-1]
                        observed[~nonzero.any(axis=1)] = True
                        mask = torch.from_numpy(observed[..., None])
                    inputs = np.stack([openecg.rank_normalize(signal) for signal in batch])
                    windows = torch.from_numpy(inputs.astype(np.float32))
                    output = model(windows, torch.zeros(len(batch), dtype=torch.long))[-1]
                    logits.append(pool(output)[:, HEAD_INDEX].cpu().numpy())
        finally:
            handle.remove()
    return np.concatenate(embeddings), np.concatenate(logits)
