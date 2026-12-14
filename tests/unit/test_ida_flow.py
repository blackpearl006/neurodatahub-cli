"""Unit tests for IDA-LONI interactive workflow."""

from unittest.mock import patch

from neurodatahub.ida_flow import IDALONIWorkflow, run_ida_workflow


class TestIDALONIWorkflow:
    """Test IDALONIWorkflow steps and download delegation."""

    def test_dry_run_workflow_succeeds_without_creating_dir(
        self, sample_ida_dataset, temp_dir
    ):
        target = temp_dir / "ida_dry"
        with (
            patch("neurodatahub.ida_flow.get_confirmation", return_value=True),
            patch(
                "neurodatahub.ida_flow.get_user_input",
                return_value="https://ida.loni.usc.edu/download/archive.zip",
            ),
            patch("neurodatahub.ida_flow.console"),
            patch("neurodatahub.downloader.display_info"),
        ):
            assert (
                run_ida_workflow(sample_ida_dataset, str(target), dry_run=True) is True
            )
            assert not target.exists()

    def test_execute_download_delegates_to_aria2c(self, sample_ida_dataset, temp_dir):
        wf = IDALONIWorkflow(sample_ida_dataset, str(temp_dir))
        with (
            patch("neurodatahub.ida_flow.check_dependency", return_value=True),
            patch("neurodatahub.ida_flow.validate_path", return_value=True),
            patch("neurodatahub.ida_flow.get_confirmation", return_value=True),
            patch(
                "neurodatahub.ida_flow.get_user_input",
                return_value="https://ida.loni.usc.edu/download/archive.zip",
            ),
            patch("neurodatahub.downloader.check_dependency", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch(
                "neurodatahub.downloader.run_command", return_value=(0, "", "")
            ) as mock_run,
            patch("neurodatahub.ida_flow.console"),
        ):
            assert wf.run_workflow(dry_run=False) is True
            mock_run.assert_called_once()
            cmd_arg = mock_run.call_args[0][0]
            assert "aria2c" in cmd_arg
            assert "https://ida.loni.usc.edu/download/archive.zip" in cmd_arg

    def test_missing_aria2c_fails_prerequisites(self, sample_ida_dataset, temp_dir):
        wf = IDALONIWorkflow(sample_ida_dataset, str(temp_dir))
        with (
            patch("neurodatahub.ida_flow.check_dependency", return_value=False),
            patch("neurodatahub.ida_flow.display_error"),
        ):
            assert wf.run_workflow(dry_run=False) is False
