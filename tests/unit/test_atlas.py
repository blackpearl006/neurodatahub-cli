"""Unit tests for atlas management module."""

from unittest.mock import patch

from neurodatahub.atlas import AtlasManager


class TestAtlasManager:
    """Test AtlasManager functionality against bundled atlases."""

    def test_load_all_10_atlases(self):
        mgr = AtlasManager()
        assert len(mgr.atlases) == 10
        assert mgr.get_atlas("aal90") is not None
        assert mgr.get_atlas("HCP_MMP_GLASSER_360") is not None

    def test_list_atlases_filters_and_zero_max_rois(self):
        mgr = AtlasManager()
        func = mgr.list_atlases(atlas_type="functional", min_rois=200, max_rois=300)
        assert set(func.keys()) == {"CRADDOCK200", "POWER264"}

        # max_rois=0 must actually filter out atlases (> 0 ROIs), not be ignored
        zero = mgr.list_atlases(max_rois=0)
        assert zero == {}

    def test_copy_atlas_and_copy_all(self, temp_dir):
        mgr = AtlasManager()
        with (
            patch("neurodatahub.atlas.display_success"),
            patch("neurodatahub.atlas.display_error"),
        ):
            assert mgr.copy_atlas("AAL90", str(temp_dir)) is True
            assert (temp_dir / "aal90.csv").exists()
            assert mgr.copy_atlas("NONEXISTENT", str(temp_dir)) is False

            all_dir = temp_dir / "all"
            assert mgr.copy_all_atlases(str(all_dir)) == 10
            assert len(list(all_dir.glob("*.csv"))) == 10

    def test_display_atlas_info_return_status(self):
        mgr = AtlasManager()
        with (
            patch("neurodatahub.atlas.console"),
            patch("neurodatahub.atlas.display_error"),
        ):
            assert mgr.display_atlas_info("AAL90") is True
            assert mgr.display_atlas_info("NONEXISTENT") is False

    def test_attribution_and_types(self):
        mgr = AtlasManager()
        with patch("neurodatahub.atlas.console"):
            mgr.display_attribution()
        types_info = mgr.get_atlas_types_info()
        assert "anatomical" in types_info
        assert "functional" in types_info
