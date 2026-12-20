"""Tests for the RBR RSK reader on a real Seapoint turbidity file."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pyrsktools")

from seasenselib.readers import RbrRskAutoReader

# First 100 samples of a Seapoint turbidity sensor on an RBR SOLO-volt logger
# (s/n 241616, mooring dsK1, May-July 2026), trimmed from the recovered .rsk.
_SEAPOINT_RSK = Path(__file__).parent / "fixtures" / "241616_first100.rsk"


def test_rsk_turbidity_keeps_file_units():
    """Turbidity carries the units the RSK file states (NTU), not none."""
    ds = RbrRskAutoReader(str(_SEAPOINT_RSK)).data
    assert ds.sizes["time"] == 100
    assert ds["turbidity"].attrs["units"] == "NTU"
    assert ds["turbidity"].attrs["rsk_units"] == "NTU"
    assert float(ds["turbidity"][0]) == pytest.approx(256.0996275, abs=1e-6)
