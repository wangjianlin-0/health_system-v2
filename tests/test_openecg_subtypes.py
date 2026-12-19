import numpy as np
import pytest

torch = pytest.importorskip('torch')
pytest.importorskip('scipy')
pytest.importorskip('sklearn')
pytest.importorskip('wfdb')

from ai_model.eval.openecg_subtype_training import contrastive_loss, subtype_code, LEFT, RIGHT
from ai_model.inference import openecg_distilled as distilled
from ai_model.inference.openecg_morphology import FEATURE_NAMES, INTERVAL_FEATURES, MorphologyReadout
from ai_model.inference.openecg_subtypes import SubtypeReadout
from ai_model.eval.openecg_mgd import reconstruct


def test_mgd_routes_gradients_only_through_visible_channels():
    features = torch.ones(3, 128, requires_grad=True)
    generator = torch.nn.Linear(128, 1024, bias=False)
    torch.nn.init.constant_(generator.weight, 1 / 128)
    masked = reconstruct(features, generator, .4, torch.Generator().manual_seed(7))
    assert masked.shape == (3, 1024)
    masked.sum().backward()
    assert (features.grad == 0).any() and (features.grad > 0).any()
    torch.testing.assert_close(reconstruct(features, generator, 0, torch.Generator()), generator(features))


def test_subtype_labels_preserve_four_class_scope():
    assert subtype_code(3, {'164909002'}, LEFT, RIGHT) == 1
    assert subtype_code(3, {'59118001'}, LEFT, RIGHT) == 2
    assert subtype_code(3, {'733534002', '713427006'}, LEFT, RIGHT) == 3
    assert subtype_code(0, {'59118001'}, LEFT, RIGHT) == 0
    with pytest.raises(ValueError):
        subtype_code(3, set(), LEFT, RIGHT)


def test_subtype_model_preserves_frozen_base_and_round_trips(tmp_path, monkeypatch):
    stock = {
        'mean': np.zeros(128), 'scale': np.ones(128), 'coef': np.ones((4, 128)),
        'intercept': np.zeros(4), 'class_bias': np.zeros(4),
    }
    monkeypatch.setattr(distilled, '_load_assets', lambda: stock)
    base = MorphologyReadout(distilled.DistilledReadout(), len(INTERVAL_FEATURES)).eval()
    model = SubtypeReadout(base, len(FEATURE_NAMES))
    data = (torch.randn(4, 128), torch.randn(4, 640), torch.randn(4, len(FEATURE_NAMES)))
    model.set_scaler(data[-1])
    model.train()
    assert not model.base.training
    assert not any(p.requires_grad for p in model.base.parameters())
    prediction, auxiliary, embedding = model(*data)
    torch.testing.assert_close(prediction, base(*data))
    assert auxiliary.shape == (4, 2)
    loss = contrastive_loss(embedding, torch.tensor([0, 0, 1, 1]))
    loss.backward()
    assert torch.isfinite(loss) and model.shared[0].weight.grad is not None
    assert contrastive_loss(embedding.detach(), torch.arange(4)).item() == 0
    model.eval()
    checkpoint = tmp_path / 'multi.pt'
    model.save_checkpoint(checkpoint)
    loaded = SubtypeReadout.load_checkpoint(checkpoint)
    torch.testing.assert_close(loaded(*data)[0], model(*data)[0])
