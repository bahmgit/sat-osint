import pytest

from imagery import Grid
from views import locate, pixel


def test_coordinate_index_roundtrip_uses_pixel_centers():
    grid = Grid((56.1, 26.5, 56.8, 27.2))
    candidate = {"row": 100.25, "col": 200.75}
    lon, lat = locate(grid, candidate)
    col, row = pixel(grid, lon, lat)
    assert col == pytest.approx(201.25, abs=1e-6)
    assert row == pytest.approx(100.75, abs=1e-6)
