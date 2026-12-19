import numpy as np
import pytest

torch = pytest.importorskip('torch')
pytest.importorskip('scipy')

from ai_model.inference import openecg_distilled as distilled
from ai_model.inference.openecg_morphology import (
    FEATURE_NAMES, INTERVAL_FEATURES, MorphologyReadout, morphology_features,
)


def test_waveform_features_have_fixed_shape_when_waves_are_missing():
    signal = np.sin(np.arange(5000) * 0.02)
    frame = np.zeros(5000, dtype=np.uint8)
    frame[100:150] = 1
    frame[180:240] = 2
    frame[300:380] = 3
    frame[600:650] = 1
    frame[680:740] = 2
    values = dict(zip(FEATURE_NAMES, morphology_features(signal, frame), strict=True))
    assert values['qrs_ms_median'] == 120
    assert values['pr_ms_median'] == 160
    assert values['pr_pair_fraction'] == 1
    missing = morphology_features(signal, np.zeros_like(frame))
    assert missing.shape == (len(FEATURE_NAMES),)
    assert np.isfinite(missing).all()
    assert not missing.any()


def test_fusion_preserves_initial_rhythm_and_round_trips(tmp_path, monkeypatch):
    stock = {
        'mean': np.zeros(128), 'scale': np.ones(128), 'coef': np.ones((4, 128)),
        'intercept': np.zeros(4), 'class_bias': np.zeros(4),
    }
    monkeypatch.setattr(distilled, '_load_assets', lambda: stock)
    torch.manual_seed(3)
    rhythm = distilled.DistilledReadout()
    fusion = MorphologyReadout(rhythm, len(INTERVAL_FEATURES)).eval()
    features = torch.randn(3, 128), torch.randn(3, 640), torch.randn(3, len(FEATURE_NAMES))
    fusion.set_scaler(features[-1])
    torch.testing.assert_close(fusion(*features), rhythm(*features[:2])[0])
    assert not any(parameter.requires_grad for parameter in fusion.rhythm.parameters())
    with torch.no_grad():
        fusion.fusion[-1].bias[3] = 0.5
    checkpoint = tmp_path / 'fusion.pt'
    fusion.save_checkpoint(checkpoint)
    loaded = MorphologyReadout.load_checkpoint(checkpoint)
    torch.testing.assert_close(loaded(*features), fusion(*features))
