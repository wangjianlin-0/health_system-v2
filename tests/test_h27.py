import numpy as np
import pytest

from ai_model.inference import h27
from ai_model.inference.edge_worker import VENDOR
from ai_model.inference.h27.int8_reference import Int8Reference, quantize


def test_quantize_rounding_and_zero():
    values, scale = quantize([127, .5, -.5, 0])
    assert scale == 1
    assert values.tolist() == [127, 1, -1, 0]
    assert quantize([0])[1] == 2**-24


def test_causal_history():
    pos = np.cumsum(np.arange(450, 510))
    np.testing.assert_array_equal(h27.history(pos)[:40], h27.history(pos[:40]))
    assert h27.history(pos)[1, -1] == .25


@pytest.mark.skipif(not h27.supported(), reason='Windows AVX512 VNNI')
def test_native_matches_fpga_reference():
    torch = pytest.importorskip('torch')
    asset = VENDOR / 'model/cnn_fourclass/assets/fold_0.pt'
    state = torch.load(asset, map_location='cpu', weights_only=True)
    ref = Int8Reference({k: v.numpy() for k, v in state.items()})
    inputs = np.random.default_rng(42).normal(size=(16, 261)).astype(np.float32)
    inputs[0] = 0
    kernel = h27.Kernel()
    expected = np.stack([ref.forward(row) for row in inputs])
    np.testing.assert_allclose(kernel(inputs), expected, rtol=0, atol=2e-5)
    with pytest.raises(ValueError):
        kernel(inputs[:, :-1])
    inputs[0, 0] = np.nan
    with pytest.raises(ValueError):
        kernel(inputs)
