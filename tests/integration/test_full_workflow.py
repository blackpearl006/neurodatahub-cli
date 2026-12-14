"""Integration tests for full workflow scenarios."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from neurodatahub.cli import main
from neurodatahub.datasets import DatasetManager


class TestFullWorkflow:
    """Test complete workflows from CLI to download."""

    @pytest.fixture
    def integration_setup(self, temp_dir):
        """Set up integration test environment with a real DatasetManager."""
        datasets_config = {
            "datasets": {
                "TEST_INDI": {
                    "name": "Test INDI Dataset",
                    "category": "indi",
                    "description": "Test dataset for integration testing",
                    "size": "~10MB",
                    "auth_required": False,
                    "download_method": "aws_s3",
                    "source": {
                        "type": "s3",
                        "uri": "s3://test-bucket/data/",
                        "no_sign_request": True,
                    },
                    "website": "https://example.com/test-indi",
                },
                "TEST_AUTH": {
                    "name": "Test Auth Dataset",
                    "category": "independent",
                    "description": "Test dataset requiring authentication",
                    "size": "~50MB",
                    "auth_required": True,
                    "download_method": "aws_credentials",
                    "source": {
                        "type": "s3",
                        "uri": "s3://private-bucket/data/",
                        "no_sign_request": False,
                    },
                    "website": "https://example.com/test-auth",
                },
                "TEST_IDA": {
                    "name": "Test IDA Dataset",
                    "category": "ida",
                    "description": "Test IDA-LONI dataset",
                    "size": "~100MB",
                    "auth_required": True,
                    "download_method": "ida_loni",
                    "source": {
                        "type": "ida_loni",
                        "ida_url": "https://ida.loni.usc.edu/login.jsp?project=TEST",
                    },
                    "website": "https://ida.loni.usc.edu/",
                    "ida_url": "https://ida.loni.usc.edu/login.jsp?project=TEST",
                },
            },
            "categories": {
                "indi": {
                    "name": "Test INDI",
                    "description": "Test INDI category",
                    "auth_required": False,
                    "download_method": "aws_s3",
                },
                "independent": {
                    "name": "Test Independent",
                    "description": "Test independent category",
                    "auth_required": "varies",
                    "download_method": "varies",
                },
                "ida": {
                    "name": "Test IDA",
                    "description": "Test IDA category",
                    "auth_required": True,
                    "download_method": "ida_loni",
                },
            },
            "download_methods": {
                "aws_s3": {
                    "name": "AWS S3",
                    "description": "Test AWS S3 method",
                    "dependencies": ["awscli"],
                },
                "aws_credentials": {
                    "name": "AWS with Credentials",
                    "description": "Test AWS with credentials",
                    "dependencies": ["awscli"],
                },
                "ida_loni": {
                    "name": "IDA-LONI Interactive",
                    "description": "Test IDA interactive method",
                    "dependencies": ["aria2c"],
                },
            },
        }

        datasets_file = temp_dir / "datasets.json"
        with open(datasets_file, "w", encoding="utf-8") as f:
            json.dump(datasets_config, f)

        manager = DatasetManager(config_path=datasets_file)
        return {
            "datasets_file": datasets_file,
            "manager": manager,
            "config": datasets_config,
            "download_dir": temp_dir / "downloads",
        }

    def test_list_and_info_workflow(self, integration_setup):
        """Test listing datasets and getting info."""
        runner = CliRunner()

        with patch("neurodatahub.cli.dataset_manager", integration_setup["manager"]):
            result = runner.invoke(main, ["--list"])
            assert result.exit_code == 0
            assert "TEST_INDI" in result.output

            result = runner.invoke(main, ["--list", "--category", "indi"])
            assert result.exit_code == 0
            assert "TEST_INDI" in result.output
            assert "TEST_AUTH" not in result.output

            result = runner.invoke(main, ["info", "TEST_INDI"])
            assert result.exit_code == 0
            assert "s3://test-bucket/data/" in result.output

    def test_search_workflow(self, integration_setup):
        """Test the search functionality workflow."""
        runner = CliRunner()

        with patch("neurodatahub.cli.dataset_manager", integration_setup["manager"]):
            result = runner.invoke(main, ["search", "INDI"])
            assert result.exit_code == 0
            assert "TEST_INDI" in result.output

            result = runner.invoke(main, ["search", "integration"])
            assert result.exit_code == 0
            assert "TEST_INDI" in result.output

    def test_check_dependencies_workflow(self):
        """Test the dependency checking workflow."""
        runner = CliRunner()

        with (
            patch("neurodatahub.cli.display_info") as mock_info,
            patch("neurodatahub.utils.get_dependency_status") as mock_status,
        ):
            mock_status.return_value = {
                "awscli": True,
                "aria2c": False,
                "datalad": True,
                "git": True,
            }

            result = runner.invoke(main, ["check"])
            assert result.exit_code == 0
            mock_info.assert_called_with("Checking system dependencies...")

    def test_no_auth_download_workflow(self, integration_setup):
        """Test complete download workflow for dataset not requiring auth."""
        runner = CliRunner()
        download_dir = integration_setup["download_dir"]

        def fake_s3_sync(cmd, capture_output=False):
            download_dir.mkdir(parents=True, exist_ok=True)
            (download_dir / "sub-01_T1w.nii.gz").write_bytes(b"data")
            return (0, "success", "")

        with (
            patch("neurodatahub.cli.dataset_manager", integration_setup["manager"]),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=True),
            patch(
                "neurodatahub.downloader.run_command", side_effect=fake_s3_sync
            ) as mock_run,
            patch("neurodatahub.cli.get_confirmation", return_value=True),
            patch("neurodatahub.cli._prompt_telemetry_consent"),
            patch("neurodatahub.cli.maybe_prompt_feedback"),
        ):
            result = runner.invoke(main, ["pull", "TEST_INDI", str(download_dir)])
            assert result.exit_code == 0
            mock_run.assert_called_once()
            cmd_arg = mock_run.call_args[0][0]
            assert "s3://test-bucket/data/" in cmd_arg

    def test_auth_required_download_workflow(self, integration_setup):
        """Test download workflow for dataset requiring AWS authentication."""
        runner = CliRunner()
        download_dir = integration_setup["download_dir"]

        def fake_s3_sync(cmd, capture_output=False):
            download_dir.mkdir(parents=True, exist_ok=True)
            (download_dir / "sub-01.nii.gz").write_bytes(b"data")
            return (0, "success", "")

        with (
            patch("neurodatahub.cli.dataset_manager", integration_setup["manager"]),
            patch("neurodatahub.utils.has_aws_credentials", return_value=True),
            patch("neurodatahub.auth.has_aws_credentials", return_value=True),
            patch("neurodatahub.downloader.has_aws_credentials", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=True),
            patch(
                "neurodatahub.downloader.run_command", side_effect=fake_s3_sync
            ) as mock_run,
            patch("neurodatahub.cli.get_confirmation", return_value=True),
            patch("neurodatahub.cli._prompt_telemetry_consent"),
            patch("neurodatahub.cli.maybe_prompt_feedback"),
        ):
            result = runner.invoke(main, ["pull", "TEST_AUTH", str(download_dir)])
            assert result.exit_code == 0
            mock_run.assert_called_once()
            assert "s3://private-bucket/data/" in mock_run.call_args[0][0]

    def test_ida_download_workflow(self, integration_setup):
        """Test IDA-LONI download workflow."""
        runner = CliRunner()
        download_dir = integration_setup["download_dir"]

        with (
            patch("neurodatahub.cli.dataset_manager", integration_setup["manager"]),
            patch("neurodatahub.ida_flow.check_dependency", return_value=True),
            patch("neurodatahub.ida_flow.validate_path", return_value=True),
            patch("neurodatahub.ida_flow.get_confirmation", return_value=True),
            patch(
                "neurodatahub.ida_flow.get_user_input",
                return_value="https://ida.loni.usc.edu/download/test",
            ),
            patch("neurodatahub.downloader.check_dependency", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch(
                "neurodatahub.downloader.run_command", return_value=(0, "success", "")
            ) as mock_run,
            patch("neurodatahub.cli.get_confirmation", return_value=True),
            patch("neurodatahub.cli._prompt_telemetry_consent"),
            patch("neurodatahub.cli.maybe_prompt_feedback"),
        ):
            result = runner.invoke(main, ["pull", "TEST_IDA", str(download_dir)])
            assert result.exit_code == 0
            mock_run.assert_called_once()

    def test_dry_run_workflow_does_not_create_dir(self, integration_setup):
        """Test dry run workflow does not touch filesystem."""
        runner = CliRunner()
        download_dir = integration_setup["download_dir"]

        with patch("neurodatahub.cli.dataset_manager", integration_setup["manager"]):
            result = runner.invoke(
                main, ["pull", "TEST_INDI", str(download_dir), "--dry-run"]
            )
            assert result.exit_code == 0
            assert not download_dir.exists()
            assert "s3://test-bucket/data/" in result.output

    def test_error_recovery_workflow(self, integration_setup):
        """Test error recovery scenarios return non-zero exit codes."""
        runner = CliRunner()
        download_dir = integration_setup["download_dir"]

        with patch("neurodatahub.cli.dataset_manager", integration_setup["manager"]):
            result = runner.invoke(main, ["pull", "NONEXISTENT", str(download_dir)])
            assert result.exit_code == 1
            assert "not found" in result.output

        with (
            patch("neurodatahub.cli.dataset_manager", integration_setup["manager"]),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=False),
            patch("neurodatahub.cli.get_confirmation", return_value=True),
        ):
            result = runner.invoke(main, ["pull", "TEST_INDI", str(download_dir)])
            assert result.exit_code == 1

    def test_interrupted_download_workflow(self, integration_setup):
        """Test handling of interrupted downloads."""
        runner = CliRunner()
        download_dir = integration_setup["download_dir"]

        with (
            patch("neurodatahub.cli.dataset_manager", integration_setup["manager"]),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=True),
            patch("neurodatahub.downloader.run_command", side_effect=KeyboardInterrupt),
            patch("neurodatahub.cli.get_confirmation", return_value=True),
        ):
            result = runner.invoke(main, ["pull", "TEST_INDI", str(download_dir)])
            assert result.exit_code != 0


class TestRealDatasetIntegration:
    """Test integration with real dataset configurations."""

    def test_real_dataset_validation(self):
        """Test validation of real dataset entries."""
        datasets_file = (
            Path(__file__).parent.parent.parent
            / "neurodatahub"
            / "data"
            / "datasets.json"
        )
        assert datasets_file.exists()

        with open(datasets_file, encoding="utf-8") as f:
            config = json.load(f)

        required_dataset_fields = [
            "name",
            "category",
            "description",
            "auth_required",
            "download_method",
            "source",
        ]

        for dataset_id, dataset in config["datasets"].items():
            for field in required_dataset_fields:
                assert field in dataset, f"Dataset {dataset_id} missing field {field}"
            assert (
                dataset["category"] in config["categories"]
            ), f"Dataset {dataset_id} has invalid category {dataset['category']}"
            assert (
                dataset["download_method"] in config["download_methods"]
            ), f"Dataset {dataset_id} has invalid method {dataset['download_method']}"

    def test_cli_with_real_config(self):
        """Test CLI commands with real configuration."""
        runner = CliRunner()

        result = runner.invoke(main, ["--list"])
        assert result.exit_code == 0

        result = runner.invoke(main, ["categories"])
        assert result.exit_code == 0

        result = runner.invoke(main, ["stats"])
        assert result.exit_code == 0

        for ds in ("Pixar", "Lexical", "CamCAN"):
            result = runner.invoke(main, ["info", ds])
            assert result.exit_code == 0


class TestConcurrentOperations:
    """Test rapid successive calls and manager isolation."""

    def test_multiple_cli_instances(self, temp_dir, mock_datasets_config):
        """Test multiple CLI invocations in sequence."""
        datasets_file = temp_dir / "datasets.json"
        datasets_file.write_text(json.dumps(mock_datasets_config), encoding="utf-8")
        manager = DatasetManager(config_path=datasets_file)
        runner = CliRunner()

        with patch("neurodatahub.cli.dataset_manager", manager):
            results = [runner.invoke(main, ["--list"]).exit_code for _ in range(5)]
            assert all(code == 0 for code in results)

    def test_dataset_manager_isolation(self, temp_dir, mock_datasets_config):
        """Test multiple DatasetManager instances load identically."""
        datasets_file = temp_dir / "datasets.json"
        datasets_file.write_text(json.dumps(mock_datasets_config), encoding="utf-8")

        managers = [DatasetManager(config_path=datasets_file) for _ in range(3)]
        first_datasets = set(managers[0].datasets.keys())
        for manager in managers[1:]:
            assert set(manager.datasets.keys()) == first_datasets


class TestLargeDatasetHandling:
    """Test handling of large dataset configurations."""

    def test_large_dataset_list(self, temp_dir):
        """Test handling of large numbers of datasets."""
        large_config = {
            "datasets": {},
            "categories": {
                "test": {
                    "name": "Test",
                    "description": "Test category",
                    "auth_required": False,
                }
            },
            "download_methods": {
                "aws_s3": {
                    "name": "AWS S3",
                    "description": "Test method",
                    "dependencies": [],
                }
            },
        }

        for i in range(1000):
            large_config["datasets"][f"TEST_{i:03d}"] = {
                "name": f"Test Dataset {i}",
                "category": "test",
                "description": f"Test dataset number {i}",
                "size": f"~{i}MB",
                "auth_required": i % 2 == 0,
                "download_method": "aws_s3",
                "source": {"type": "s3", "uri": f"s3://bucket/test_{i}/"},
                "website": f"https://example.com/test_{i}",
            }

        datasets_file = temp_dir / "large_datasets.json"
        datasets_file.write_text(json.dumps(large_config), encoding="utf-8")
        manager = DatasetManager(config_path=datasets_file)

        runner = CliRunner()
        with patch("neurodatahub.cli.dataset_manager", manager):
            assert runner.invoke(main, ["--list"]).exit_code == 0
            assert runner.invoke(main, ["search", "500"]).exit_code == 0
            assert runner.invoke(main, ["stats"]).exit_code == 0
