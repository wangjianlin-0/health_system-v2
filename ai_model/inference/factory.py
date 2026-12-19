"""Classifier factory with an explicit unavailable default."""
import os
from pathlib import Path
from typing import Protocol

OPENECG_FOUR_CLASS = 'openecg_fourclass'
OPENECG_FOUR_CLASS_CNN = 'openecg_fourclass_cnn'
# Existing clients use 'all' for automatic analysis.
ALL_MODELS = 'all'
STANDARD_TRIO = 'standard_trio'
DISTILLED = 'openecg_distilled'
WITH_FOUR_CLASS = 'all_with_fourclass'
ANALYSIS_MODEL_TYPES = (ALL_MODELS, STANDARD_TRIO, WITH_FOUR_CLASS, 'cnn', 'hgb', 'ensemble', 'openecg', OPENECG_FOUR_CLASS, OPENECG_FOUR_CLASS_CNN, 'none')

class Classifier(Protocol):
    def predict(self, processed: dict) -> dict: ...

def load_classifier(model_type: str = 'none', model_path: str = '') -> Classifier | None:
    if model_type in ('', 'none', 'unavailable'):
        return None
    if model_type == 'openecg':
        from ai_model.inference.openecg_adapter import OpenEcgClassifier
        return OpenEcgClassifier()
    if model_type == DISTILLED:
        from ai_model.inference.openecg_fourclass import BalancedDistilledClassifier
        return BalancedDistilledClassifier()
    if model_type == OPENECG_FOUR_CLASS:
        from ai_model.inference.openecg_fourclass import OpenEcgFourClassClassifier
        return OpenEcgFourClassClassifier()
    if model_type in ('cnn', 'hgb'):
        from ai_model.inference.edge_adapter import EdgeClassifier
        return EdgeClassifier(model_type)
    if model_type == 'ensemble':
        from ai_model.inference.ensemble_beat_adapter import EnsembleBeatClassifier
        return EnsembleBeatClassifier()
    raise ValueError(f'不支持的分类器: {model_type}')


def configured_classifier() -> Classifier | None:
    model_type = os.environ.get('ECG_MODEL_TYPE')
    if model_type is None:
        env_file = Path(__file__).resolve().parents[2] / '.env'
        try:
            for line in env_file.read_text(encoding='utf-8').splitlines():
                key, separator, value = line.partition('=')
                if separator and key.strip() == 'ECG_MODEL_TYPE':
                    model_type = value.strip().strip('"').strip("'")
                    break
        except OSError:
            pass
    return load_classifier(model_type or 'none')

def predict(model: Classifier | None, signal_data: dict) -> dict:
    if model is None:
        return {'status': 'model_unavailable', 'label': None, 'confidence': None,
                'model_version': None, 'explanation': '真实模型尚未接入，不输出正常或异常分类'}
    return model.predict(signal_data)
