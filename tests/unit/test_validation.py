"""Unit tests for dataset configuration validation."""

import json
from pathlib import Path

from neurodatahub.validation import DatasetValidator, validate_datasets_config


class TestDatasetValidator:
    """Test DatasetValidator and validate_datasets_config."""

    def test_real_datasets_json_is_valid(self):
        datasets_file = (
            Path(__file__).parent.parent.parent
            / "neurodatahub"
            / "data"
            / "datasets.json"
        )
        valid, issues = validate_datasets_config(datasets_file)
        assert valid is True, f"Unexpected validation issues: {issues}"
        assert issues == []

    def test_rejects_lowercase_id_and_invalid_source(self):
        validator = DatasetValidator()
        bad_ds = {
            "name": "Bad Dataset",
            "category": "openneuro",
            "description": "A bad dataset configuration",
            "auth_required": False,
            "download_method": "aws_s3",
            "source": {"type": "openneuro", "accession": "invalid_acc"},
        }
        assert validator.validate_dataset("BadId", bad_ds) is False
        assert any("uppercase" in err for err in validator.errors)
        assert any("dsXXXXXX" in err for err in validator.errors)

    def test_rejects_incompatible_method_and_source(self):
        validator = DatasetValidator()
        mismatch = {
            "name": "Mismatch",
            "category": "indi",
            "description": "Mismatched method and source",
            "auth_required": True,
            "download_method": "aws_credentials",
            "source": {
                "type": "s3",
                "uri": "s3://bucket/path/",
                "no_sign_request": True,
            },
        }
        assert validator.validate_dataset("MISMATCH", mismatch) is False
        assert any("no_sign_request" in err for err in validator.errors)

    def test_validate_datasets_config_handles_bad_file(self, temp_dir):
        bad_file = temp_dir / "bad.json"
        bad_file.write_text("{not json", encoding="utf-8")
        valid, issues = validate_datasets_config(bad_file)
        assert valid is False
        assert "Invalid JSON" in issues[0]

        missing = temp_dir / "missing.json"
        valid2, issues2 = validate_datasets_config(missing)
        assert valid2 is False

        incomplete = temp_dir / "incomplete.json"
        incomplete.write_text(json.dumps({"datasets": {}}), encoding="utf-8")
        valid3, issues3 = validate_datasets_config(incomplete)
        assert valid3 is False
