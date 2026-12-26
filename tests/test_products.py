"""Offline product contracts using synthetic Earth Engine arrays and real Zarr stores."""

from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from s5p_grits.gee import FILL_VALUE, list_observations, read_image_window
from s5p_grits.grid import parse_grid_id
from s5p_grits.inventory import create_gee_plan
from s5p_grits.products import PRODUCTS, product_spec
from s5p_grits.store import OrbitStore
from s5p_grits.visualize import create_quicklook


@pytest.mark.parametrize("mode", ["offl", "nrti"])
def test_product_contracts(mode):
    primary = {
        "aer_ai": ("absorbing_aerosol_index", "1", 6),
        "cloud": ("cloud_fraction", "1", 11),
        "no2": ("tropospheric_NO2_column_number_density", "mol m-2", 3),
        "so2": ("SO2_column_number_density", "mol m-2", 2),
        "co": ("CO_column_number_density", "mol m-2", 2),
    }
    assert PRODUCTS.keys() == primary.keys()
    for key, (band, unit, count) in primary.items():
        spec = product_spec(key, mode)
        assert spec.collection_id == f"COPERNICUS/S5P/{mode.upper()}/L3_{key.upper()}"
        assert spec.processing_mode == mode
        assert spec.bands[0] == band and spec.units[0] == unit
        assert len(spec.bands) == len(spec.units) == len(spec.valid_ranges) == count
    assert product_spec("no2", mode).bands[1:] == ("NO2_column_number_density", "cloud_fraction")
    assert product_spec("so2", mode).bands[1:] == ("cloud_fraction",)
    assert product_spec("co", mode).bands[1:] == ("cloud_height",)


@pytest.mark.parametrize("key", ["no2", "so2", "co"])
def test_signed_retrievals_and_independent_source_masks(key):
    spec = product_spec(key, "offl")
    masks = [f"valid_{i:02d}" for i in range(len(spec.bands))]
    dtype = [(name, "f4") for name in (*spec.bands, *masks)]
    raw = np.ones((100, 100), dtype=dtype)
    raw[spec.bands[0]][0, :7] = [-1e-6, 0, 1e-5, 2e-5, FILL_VALUE, np.inf, np.nan]
    raw[masks[0]][0, 0] = 0.3
    raw[masks[0]][0, 3] = 0
    raw[spec.bands[-1]][0, 0] = -1
    ee, image = Mock(), Mock()
    ee.data.computePixels.return_value = raw
    values, valid = read_image_window(ee, spec, image, parse_grid_id("N39_E116"))
    image.select.assert_called_once_with(list(spec.bands))
    science = image.select.return_value.toFloat.return_value
    science.unmask.assert_called_once_with(float(FILL_VALUE), sameFootprint=False)
    mask = science.select.return_value.mask.return_value
    mask.gt.assert_called_with(0)
    binary = mask.gt.return_value.rename.return_value.toUint8.return_value
    binary.unmask.assert_called_with(0, sameFootprint=False)
    np.testing.assert_array_equal(valid[0, 0, :7], [True, True, True, False, False, False, False])
    np.testing.assert_allclose(values[0, 0, :3], [-1e-6, 0, 1e-5])
    assert np.isnan(values[~valid]).all()
    assert valid[-1, 0, 3]
    assert valid[-1, 0, 0] == (key == "co")


def test_pilot_keeps_broad_orbits_but_skips_disjoint_bounds():
    ee = Mock()
    bounded = ee.ImageCollection.return_value.filterDate.return_value.filterBounds.return_value
    collection = bounded.filter.return_value.filter.return_value.sort.return_value
    collection.size.return_value.getInfo.return_value = 5
    metadata = collection.toList.return_value.map.return_value.getInfo
    metadata.return_value = [
        {"system:index": "broad", "LON_MIN": -179, "LON_MAX": 179},
        {"system:index": "local", "LON_MIN": 110, "LON_MAX": 120},
        {"system:index": "remote", "LON_MIN": -90, "LON_MAX": -70},
        {"system:index": "wrapped", "LON_MIN": 170, "LON_MAX": -170},
        {"system:index": "polar", "LAT_MIN": 60, "LAT_MAX": 90},
    ]
    observations, _ = list_observations(
        ee, product_spec("so2", "offl"), parse_grid_id("N39_E116"), "2023-12-01", "2023-12-07", 5
    )
    assert [obs.system_index for obs in observations] == ["broad", "local"]
    metadata.assert_called_once()
    ee.data.computePixels.assert_not_called()


def _inventory_ee(assets, covered):
    ee = Mock()
    collection = ee.ImageCollection.return_value.filterDate.return_value.sort.return_value
    collection.size.return_value.getInfo.return_value = assets
    collection.toList.return_value.map.return_value.getInfo.return_value = [
        {"system:index": "synthetic", "system:time_start": 1_735_689_600_000, "ORBIT": 1}
    ]
    ee.Image.cat.return_value.reduceRegions.return_value.getInfo.return_value = {
        "features": [{"properties": {"grid_id": "N40_W074", "max": int(covered)}}]
    }
    return ee


@pytest.mark.parametrize("assets, covered", [(0, False), (1, False), (1, True)])
def test_no2_inventory_screens_troposphere_and_preserves_empty_schema(tmp_path, assets, covered):
    aoi = tmp_path / "aoi.parquet"
    pd.DataFrame({"grid_id": ["N40_W074"]}).to_parquet(aoi, index=False)
    ee = _inventory_ee(assets, covered)
    plan = create_gee_plan(ee, "offl", ["no2"], aoi, "2025-01-01", "2025-01-02", tmp_path)
    if assets:
        ee.Image.return_value.select.assert_called_once_with("tropospheric_NO2_column_number_density")
        mask = ee.Image.return_value.select.return_value.mask.return_value
        reduction = ee.Image.cat.return_value.reduceRegions.call_args.kwargs
        assert reduction["crsTransform"] == [0.01, 0, -180, 0, -0.01, 90]
        mask.gt.assert_called_once_with(0)
        mask.gt.return_value.unmask.assert_called_once_with(0, sameFootprint=False)
    manifest = pd.read_parquet(tmp_path / "manifest.parquet")
    assert plan["products"] == ["no2"]
    assert plan["tasks"] == len(manifest) == int(covered)
    assert manifest["expected_bands"].tolist() == ([3] if covered else [])
    assert plan["uncompressed_bytes"] == (150_000 if covered else 0)
    assert pd.read_parquet(tmp_path / "orbit_pairs.parquet").empty


def test_resume_requires_same_request_and_verifies_frozen_outputs(tmp_path):
    aoi = tmp_path / "selected_grids.parquet"
    pd.DataFrame({"grid_id": ["N40_W074"]}).to_parquet(aoi, index=False)
    request = {
        "processing_mode": "offl",
        "product_keys": ["no2"],
        "aoi_path": aoi,
        "start": "2025-01-01",
        "end": "2025-01-03",
        "output_dir": tmp_path,
    }
    ee = _inventory_ee(1, True)
    ee.Image.cat.return_value.reduceRegions.return_value.getInfo.side_effect = RuntimeError("stopped")
    with pytest.raises(RuntimeError, match="stopped"):
        create_gee_plan(ee, **request)
    assert not (tmp_path / "plan.json").exists()
    with pytest.raises(FileExistsError):
        create_gee_plan(None, **request)
    for change in (
        {"start": "2024-12-31"},
        {"end": "2025-01-04"},
        {"end": "2025-01-02"},
        {"processing_mode": "nrti"},
        {"product_keys": ["co"]},
    ):
        with pytest.raises(ValueError, match="request differs"):
            create_gee_plan(None, reuse_inventory=True, **(request | change))

    resumed = _inventory_ee(1, True)
    plan = create_gee_plan(resumed, **request, reuse_inventory=True)
    resumed.ImageCollection.assert_not_called()
    assert plan["inventory_reused"] and plan["tasks"] == 1
    frozen = (tmp_path / "plan.json").read_bytes()
    with pytest.raises(FileExistsError):
        create_gee_plan(None, **request)
    same = create_gee_plan(None, **request, reuse_inventory=True)
    assert same["plan_reused"] and same["plan_id"] == plan["plan_id"]
    assert (tmp_path / "plan.json").read_bytes() == frozen
    (tmp_path / "manifest.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="manifest.parquet checksum"):
        create_gee_plan(None, **request, reuse_inventory=True)
    (tmp_path / "inventory.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Inventory checksum"):
        create_gee_plan(None, **request, reuse_inventory=True)


def test_quicklook_all_products_relative_catalog(tmp_path: Path):
    cell = parse_grid_id("N40_W074")
    records = []
    root = tmp_path / "archive"
    specs = [product_spec(key, "offl") for key in PRODUCTS] + [product_spec("no2", "nrti")]
    for spec in specs:
        path = f"{spec.key}-{spec.processing_mode}.zarr"
        store = OrbitStore(root / path, spec, cell)
        store.group.attrs["synthetic"] = True
        values = np.zeros((len(spec.bands), cell.height, cell.width), dtype=np.float32)
        values[0] = np.linspace(0, 1, cell.width)
        values[:, :4] = np.nan
        time_ms = 1_735_689_600_000
        index = store.write("synthetic", cell, values, np.isfinite(values), time_ms, 1)
        records.append(
            {
                "product_key": spec.key,
                "synthetic": True,
                "grid_id": cell.grid_id,
                "parent_grid_id": cell.parent_grid_id,
                "collection_id": spec.collection_id,
                "system_index": "synthetic",
                "orbit": 1,
                "time_start_ms": time_ms,
                "observation_index": index,
                "zarr_path": path,
            }
        )
    catalog = tmp_path / "catalog.parquet"
    pd.DataFrame(records).to_parquet(catalog, index=False)
    image = create_quicklook(catalog, tmp_path / "quicklook.svg", dpi=72, data_root=root)
    content = image.read_text(encoding="utf-8")
    assert "SYNTHETIC DATA" in content and "OFFL" in content and "NRTI" in content
    assert "mol m⁻²" in content
    with pytest.raises(FileExistsError):
        create_quicklook(catalog, image, data_root=root)
    assert image.read_text(encoding="utf-8") == content
    records[0]["observation_index"] = -1
    pd.DataFrame(records).to_parquet(catalog, index=False)
    with pytest.raises(ValueError, match="observation index"):
        create_quicklook(catalog, tmp_path / "invalid.png", data_root=root)
