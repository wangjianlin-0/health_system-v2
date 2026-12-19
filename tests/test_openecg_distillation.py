import numpy as np
import pytest

torch = pytest.importorskip('torch')
pytest.importorskip('wfdb')
pytest.importorskip('pandas')
pytest.importorskip('sklearn')

from ai_model.eval.openecg_domain_distill import GradientReversal
from ai_model.inference import openecg_distilled as distilled


def test_convolution_means_preserve_lora_output():
    torch.manual_seed(17)
    signal = torch.randn(2, 128, 57)
    delta = torch.randn(128, 128, 5) * 0.01
    expected = torch.nn.functional.conv1d(signal, delta, padding=2).mean(dim=-1)
    actual = torch.nn.functional.linear(distilled._convolution_statistics(signal), delta.flatten(1))
    torch.testing.assert_close(actual, expected, rtol=1e-5, atol=1e-6)


def test_student_checkpoint_round_trip_and_real_update(tmp_path, monkeypatch):
    stock = {
        'mean': np.zeros(128), 'scale': np.ones(128), 'coef': np.zeros((4, 128)),
        'intercept': np.zeros(4), 'class_bias': np.zeros(4),
    }
    monkeypatch.setattr(distilled, '_load_assets', lambda: stock)
    model = distilled.DistilledReadout(rank=4, alpha=4)
    embeddings = torch.randn(2, 128)
    statistics = torch.randn(2, 640)
    with torch.no_grad():
        assert torch.count_nonzero(model.merged_delta()) == 0
        model.up.weight.fill_(0.1)
        model.head.weight.fill_(0.2)
        assert torch.count_nonzero(model.merged_delta()) > 0
        original = model(embeddings, statistics)[0]
    checkpoint = tmp_path / 'candidate.pt'
    model.save_checkpoint(checkpoint)
    loaded = distilled.DistilledReadout.load_checkpoint(checkpoint)
    with torch.no_grad():
        torch.testing.assert_close(loaded(embeddings, statistics)[0], original)


def test_domain_adversarial_reverses_feature_gradient_only():
    hidden = torch.tensor([1.0, 2.0], requires_grad=True)
    head = torch.tensor([3.0, 4.0], requires_grad=True)
    (GradientReversal.apply(hidden) * head).sum().backward()
    torch.testing.assert_close(hidden.grad, -head.detach())
    torch.testing.assert_close(head.grad, hidden.detach())
