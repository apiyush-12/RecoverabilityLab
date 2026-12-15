"""Phase 5: restore-failure risk prediction.

This package estimates the probability that a completed backup would fail
to restore, using only metadata that exists *before* anyone tries to
restore it. It trains nothing by itself and predicts nothing until a model
has been trained from a real Phase 4 dataset and explicitly activated.

Three rules shape everything here:

1. A prediction is an estimate, never a result. Nothing in this package
   writes to a backup's verification status.
2. A model trained on unit-test fixtures can never be activated. Origin is
   recorded at training time and checked at activation.
3. When a prediction cannot be produced, the reason is returned. There is
   no default probability anywhere in this package.
"""
from __future__ import annotations

__version__ = "0.5.0"
