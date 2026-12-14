"""Unit tests for downloader module."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from neurodatahub.downloader import (
    Aria2cDownloader,
    AwsS3Downloader,
    BaseDownloader,
    DataladDownloader,
    DownloadManager,
    RequestsDownloader,
)


class TestBaseDownloader:
    """Test BaseDownloader class."""

    def test_init(self, sample_dataset, temp_dir):
        """Test BaseDownloader initialization."""
        downloader = BaseDownloader(sample_dataset, str(temp_dir))
        assert downloader.dataset == sample_dataset
        assert downloader.target_path == temp_dir
        assert downloader.dataset_name == sample_dataset["name"]
        assert downloader.dataset_size == sample_dataset["size"]
        assert downloader.dataset_id == sample_dataset["id"]

    def test_prepare_success_no_anat_subdir(self, sample_dataset, temp_dir):
        """Test successful preparation validates path without creating anat/."""
        with (
            patch("neurodatahub.downloader.validate_path", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
        ):
            downloader = BaseDownloader(sample_dataset, str(temp_dir))
            assert downloader.prepare() is True
            assert not (temp_dir / "anat").exists()

    def test_prepare_invalid_path(self, sample_dataset, temp_dir):
        """Test preparation with invalid path."""
        with patch("neurodatahub.downloader.validate_path", return_value=False):
            downloader = BaseDownloader(sample_dataset, str(temp_dir))
            assert downloader.prepare() is False

    def test_prepare_insufficient_space(self, sample_dataset, temp_dir):
        """Test preparation with insufficient disk space."""
        with (
            patch("neurodatahub.downloader.validate_path", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=False),
        ):
            downloader = BaseDownloader(sample_dataset, str(temp_dir))
            assert downloader.prepare() is False

    def test_download_not_implemented(self, sample_dataset, temp_dir):
        """Test that download method raises NotImplementedError."""
        downloader = BaseDownloader(sample_dataset, str(temp_dir))
        with pytest.raises(NotImplementedError):
            downloader.download()


class TestAwsS3Downloader:
    """Test AwsS3Downloader class."""

    def test_init_openneuro_structured_source(self, temp_dir):
        """Test OpenNeuro structured source builds proper s3://openneuro.org URI."""
        dataset = {
            "id": "PIXAR",
            "name": "Pixar",
            "category": "openneuro",
            "download_method": "aws_s3",
            "source": {"type": "openneuro", "accession": "ds000228"},
        }
        downloader = AwsS3Downloader(dataset, str(temp_dir))
        assert downloader.is_openneuro is True
        cmds = downloader.describe_commands()
        assert len(cmds) == 1
        assert "s3://openneuro.org/ds000228" in cmds[0]
        assert "--no-sign-request" in cmds[0]

    def test_init_with_credentials(self, sample_auth_dataset, temp_dir):
        """Test initialization with credentials required."""
        downloader = AwsS3Downloader(sample_auth_dataset, str(temp_dir))
        assert downloader.requires_credentials is True
        cmds = downloader.describe_commands()
        assert "--no-sign-request" not in cmds[0]

    def test_prepare_success(self, sample_dataset, temp_dir):
        """Test successful preparation."""
        with (
            patch("neurodatahub.downloader.validate_path", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=True),
        ):
            downloader = AwsS3Downloader(sample_dataset, str(temp_dir))
            assert downloader.prepare() is True

    def test_prepare_missing_aws_cli(self, sample_dataset, temp_dir):
        """Test preparation with missing AWS CLI."""
        with (
            patch("neurodatahub.downloader.validate_path", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=False),
            patch("neurodatahub.downloader.display_error"),
        ):
            downloader = AwsS3Downloader(sample_dataset, str(temp_dir))
            assert downloader.prepare() is False

    def test_prepare_missing_credentials(self, sample_auth_dataset, temp_dir):
        """Test preparation fails when AWS credentials are not configured."""
        with (
            patch("neurodatahub.downloader.validate_path", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=True),
            patch("neurodatahub.downloader.has_aws_credentials", return_value=False),
            patch("neurodatahub.downloader.display_error"),
        ):
            downloader = AwsS3Downloader(sample_auth_dataset, str(temp_dir))
            assert downloader.prepare() is False

    def test_download_success(self, sample_dataset, temp_dir):
        """Test successful download into target_path directly."""

        def fake_sync(cmd, capture_output=False):
            (temp_dir / "sub-01_T1w.nii.gz").write_bytes(b"nifti")
            return (0, "success", "")

        with (
            patch("neurodatahub.downloader.run_command", side_effect=fake_sync),
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_success"),
            patch("time.time", side_effect=[0, 10]),
        ):
            downloader = AwsS3Downloader(sample_dataset, str(temp_dir))
            assert downloader.download() is True
            assert (temp_dir / "sub-01_T1w.nii.gz").exists()

    def test_download_empty_s3_sync_fails(self, sample_dataset, temp_dir):
        """Test that aws s3 sync exiting 0 with 0 files fails loudly."""
        with (
            patch("neurodatahub.downloader.run_command", return_value=(0, "", "")),
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_error") as mock_err,
        ):
            downloader = AwsS3Downloader(sample_dataset, str(temp_dir))
            assert downloader.download() is False
            mock_err.assert_called_once()

    def test_download_failure(self, sample_dataset, temp_dir):
        """Test failed download."""
        with (
            patch("neurodatahub.downloader.run_command", return_value=(1, "", "error")),
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_error"),
        ):
            downloader = AwsS3Downloader(sample_dataset, str(temp_dir))
            assert downloader.download() is False

    def test_download_dry_run_no_side_effects(self, sample_dataset, temp_dir):
        """Test dry run download does not invoke run_command."""
        target = temp_dir / "nonexistent_target"
        with (
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.run_command") as mock_run,
        ):
            downloader = AwsS3Downloader(sample_dataset, str(target))
            assert downloader.download(dry_run=True) is True
            mock_run.assert_not_called()
            assert not target.exists()

    def test_download_no_source(self, temp_dir):
        """Test download with no source configured."""
        dataset_no_cmd = {"name": "Test"}
        with patch("neurodatahub.downloader.display_error"):
            downloader = AwsS3Downloader(dataset_no_cmd, str(temp_dir))
            assert downloader.download() is False

    def test_download_with_metadata_urls(self, sample_dataset, temp_dir):
        """Test external metadata_urls are placed in target_path/metadata/."""
        ds = dict(sample_dataset)
        ds["metadata_urls"] = ["http://example.com/participants.tsv"]

        def fake_sync(cmd, capture_output=False):
            (temp_dir / "scan.nii.gz").write_bytes(b"data")
            return (0, "", "")

        mock_resp = MagicMock()
        mock_resp.headers = {"content-length": "4"}
        mock_resp.iter_content.return_value = [b"data"]

        with (
            patch("neurodatahub.downloader.run_command", side_effect=fake_sync),
            patch("requests.get", return_value=mock_resp),
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_success"),
            patch("time.time", side_effect=[0, 5]),
        ):
            downloader = AwsS3Downloader(ds, str(temp_dir))
            assert downloader.download() is True
            assert downloader.metadata_received is True
            assert (temp_dir / "metadata" / "participants.tsv").exists()


class TestAria2cDownloader:
    """Test Aria2cDownloader class."""

    def test_prepare_success(self, sample_dataset, temp_dir):
        """Test successful preparation."""
        with (
            patch("neurodatahub.downloader.validate_path", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=True),
        ):
            downloader = Aria2cDownloader(sample_dataset, str(temp_dir))
            assert downloader.prepare() is True

    def test_prepare_missing_aria2c(self, sample_dataset, temp_dir):
        """Test preparation with missing aria2c."""
        with (
            patch("neurodatahub.downloader.validate_path", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=False),
            patch("neurodatahub.downloader.display_error"),
        ):
            downloader = Aria2cDownloader(sample_dataset, str(temp_dir))
            assert downloader.prepare() is False

    def test_download_single_file(self, temp_dir):
        """Test downloading single file from structured source."""
        dataset = {
            "id": "IXI",
            "name": "IXI",
            "source": {"type": "http", "urls": ["http://example.com/file.tar"]},
        }
        with (
            patch(
                "neurodatahub.downloader.run_command", return_value=(0, "", "")
            ) as mock_run,
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_success"),
            patch("time.time", side_effect=[0, 10]),
        ):
            downloader = Aria2cDownloader(dataset, str(temp_dir))
            assert downloader.download() is True
            cmd_arg = mock_run.call_args[0][0]
            assert "--dir" in cmd_arg
            assert str(temp_dir) in cmd_arg
            assert "http://example.com/file.tar" in cmd_arg

    def test_download_multiple_files_oasis(self, temp_dir):
        """Test downloading multiple URLs from structured source."""
        dataset = {
            "id": "OASIS2",
            "name": "Open Access Series of Imaging Studies 2",
            "source": {
                "type": "http",
                "urls": [
                    "https://download.nrg.wustl.edu/data/OAS2_RAW_PART1.tar.gz",
                    "https://download.nrg.wustl.edu/data/OAS2_RAW_PART2.tar.gz",
                ],
            },
        }
        with (
            patch(
                "neurodatahub.downloader.run_command", return_value=(0, "", "")
            ) as mock_run,
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_success"),
            patch("time.time", side_effect=[0, 10]),
        ):
            downloader = Aria2cDownloader(dataset, str(temp_dir))
            assert downloader.download() is True
            assert mock_run.call_count == 2

    def test_download_multiple_files_failure(self, temp_dir):
        """Test failure in multiple file download."""
        dataset = {
            "id": "OASIS1",
            "name": "OASIS1",
            "source": {
                "type": "http",
                "urls": ["https://example.com/disc1.tar.gz"],
            },
        }
        with (
            patch("neurodatahub.downloader.run_command", return_value=(1, "", "error")),
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_error"),
        ):
            downloader = Aria2cDownloader(dataset, str(temp_dir))
            assert downloader.download() is False

    def test_download_no_urls(self, temp_dir):
        """Test download when no URLs configured."""
        dataset = {"name": "UNKNOWN", "source": {"type": "http", "urls": []}}
        with patch("neurodatahub.downloader.display_error"):
            downloader = Aria2cDownloader(dataset, str(temp_dir))
            assert downloader.download() is False


class TestDataladDownloader:
    """Test DataladDownloader class."""

    def test_prepare_success(self, temp_dir):
        """Test successful preparation."""
        dataset = {
            "name": "Test Dataset",
            "source": {
                "type": "datalad",
                "repository": "https://github.com/test/repo.git",
            },
        }
        with (
            patch("neurodatahub.downloader.validate_path", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.check_dependency", return_value=True),
        ):
            downloader = DataladDownloader(dataset, str(temp_dir))
            assert downloader.prepare() is True

    def test_prepare_missing_dependencies(self, temp_dir):
        """Test preparation with missing dependencies."""
        dataset = {
            "name": "Test Dataset",
            "source": {
                "type": "datalad",
                "repository": "https://github.com/test/repo.git",
            },
        }

        def mock_check_dep(cmd):
            return cmd not in ["git", "datalad"]

        with (
            patch("neurodatahub.downloader.validate_path", return_value=True),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch(
                "neurodatahub.downloader.check_dependency", side_effect=mock_check_dep
            ),
            patch("neurodatahub.downloader.display_error"),
        ):
            downloader = DataladDownloader(dataset, str(temp_dir))
            assert downloader.prepare() is False

    def test_download_success_clone_and_get_in_place(self, temp_dir):
        """Test DataLad clones directly and keeps metadata files in BIDS root."""
        dataset = {
            "id": "PNC",
            "name": "PNC",
            "category": "rbc",
            "source": {
                "type": "datalad",
                "repository": "https://github.com/ReproBrainChart/PNC_BIDS.git",
            },
            "metadata_files": ["study-PNC_desc-participants.tsv"],
        }

        def fake_run(cmd, cwd=None, capture_output=False):
            if (
                cmd[:2] == ["datalad", "get"]
                and cmd[2] == "study-PNC_desc-participants.tsv"
            ):
                (temp_dir / "study-PNC_desc-participants.tsv").write_text("sub-1\n")
            return (0, "", "")

        with (
            patch(
                "neurodatahub.downloader.run_command", side_effect=fake_run
            ) as mock_run,
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_success"),
        ):
            downloader = DataladDownloader(dataset, str(temp_dir))
            assert downloader.download() is True
            # Verify clone and get commands (no git clone + datalad clone collision)
            first_cmd = mock_run.call_args_list[0][0][0]
            second_cmd = mock_run.call_args_list[1][0][0]
            assert first_cmd == [
                "datalad",
                "clone",
                "https://github.com/ReproBrainChart/PNC_BIDS.git",
                str(temp_dir),
            ]
            assert second_cmd == ["datalad", "get", "."]
            assert mock_run.call_args_list[1][1]["cwd"] == str(temp_dir)
            # Metadata remains at BIDS root, NOT moved to metadata/
            assert (temp_dir / "study-PNC_desc-participants.tsv").exists()
            assert not (temp_dir / "metadata").exists()

    def test_download_no_repository(self, temp_dir):
        """Test download with no repository."""
        dataset = {"name": "Test Dataset", "repository": ""}
        with patch("neurodatahub.downloader.display_error"):
            downloader = DataladDownloader(dataset, str(temp_dir))
            assert downloader.download() is False

    def test_download_command_failure(self, temp_dir):
        """Test download with command failure."""
        dataset = {
            "name": "Test Dataset",
            "source": {
                "type": "datalad",
                "repository": "https://github.com/test/repo.git",
            },
        }
        with (
            patch("neurodatahub.downloader.run_command", return_value=(1, "", "error")),
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_error"),
        ):
            downloader = DataladDownloader(dataset, str(temp_dir))
            assert downloader.download() is False


class TestRequestsDownloader:
    """Test RequestsDownloader class."""

    def test_download_success(self, sample_dataset, temp_dir):
        """Test successful download directly into target_path."""
        url = "http://example.com/test.tar.gz"

        mock_response = MagicMock()
        mock_response.headers = {"content-length": "1024"}
        mock_response.iter_content.return_value = [b"chunk1", b"chunk2"]

        with (
            patch("requests.get", return_value=mock_response) as mock_get,
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_success"),
            patch("tqdm.tqdm") as mock_tqdm,
        ):
            mock_tqdm.return_value.__enter__.return_value = MagicMock()
            downloader = RequestsDownloader(sample_dataset, str(temp_dir), url)
            assert downloader.download() is True
            assert (temp_dir / "test.tar.gz").exists()
            assert mock_get.call_args[1]["timeout"] == 30

    def test_download_no_content_length(self, sample_dataset, temp_dir):
        """Test download without content-length header."""
        url = "http://example.com/test.tar.gz"
        mock_response = MagicMock()
        mock_response.headers = {}
        mock_response.iter_content.return_value = [b"test data"]

        with (
            patch("requests.get", return_value=mock_response),
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_success"),
        ):
            downloader = RequestsDownloader(sample_dataset, str(temp_dir), url)
            assert downloader.download() is True

    def test_download_request_exception(self, sample_dataset, temp_dir):
        """Test download with request exception."""
        url = "http://example.com/test.tar.gz"
        with (
            patch(
                "requests.get", side_effect=requests.RequestException("Network error")
            ),
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_error"),
        ):
            downloader = RequestsDownloader(sample_dataset, str(temp_dir), url)
            assert downloader.download() is False

    def test_download_dry_run(self, sample_dataset, temp_dir):
        """Test dry run download."""
        url = "http://example.com/test.tar.gz"
        with patch("neurodatahub.downloader.display_info"):
            downloader = RequestsDownloader(sample_dataset, str(temp_dir), url)
            assert downloader.download(dry_run=True) is True


class TestDownloadManager:
    """Test DownloadManager class."""

    def test_get_downloader_backends(self, sample_dataset, temp_dir):
        """Test downloader selection across backends."""
        manager = DownloadManager()
        assert isinstance(
            manager.get_downloader(sample_dataset, str(temp_dir)), AwsS3Downloader
        )
        assert isinstance(
            manager.get_downloader({"download_method": "aria2c"}, str(temp_dir)),
            Aria2cDownloader,
        )
        assert isinstance(
            manager.get_downloader({"download_method": "datalad"}, str(temp_dir)),
            DataladDownloader,
        )

    def test_get_downloader_non_backend_methods(self, temp_dir):
        """Test ida_loni, special, and unknown methods return None."""
        manager = DownloadManager()
        with patch("neurodatahub.downloader.display_error"):
            assert (
                manager.get_downloader({"download_method": "ida_loni"}, str(temp_dir))
                is None
            )
            assert (
                manager.get_downloader({"download_method": "special"}, str(temp_dir))
                is None
            )
        with patch("neurodatahub.downloader.display_warning"):
            assert (
                manager.get_downloader({"download_method": "unknown"}, str(temp_dir))
                is None
            )

    def test_download_dataset_success(self, sample_dataset, temp_dir):
        """Test successful dataset download."""
        manager = DownloadManager()
        mock_downloader = MagicMock()
        mock_downloader.prepare.return_value = True
        mock_downloader.download.return_value = True
        mock_downloader.metadata_received = True

        with patch.object(manager, "get_downloader", return_value=mock_downloader):
            result = manager.download_dataset(sample_dataset, str(temp_dir))
            assert result is True
            assert manager.last_metadata_received is True
            mock_downloader.prepare.assert_called_once()
            mock_downloader.download.assert_called_once_with(False)
            mock_downloader.cleanup.assert_called_once()

    def test_download_dataset_dry_run_skips_prepare(self, sample_dataset, temp_dir):
        """Test dry_run=True skips prepare() so no folders/disk checks run."""
        manager = DownloadManager()
        mock_downloader = MagicMock()
        mock_downloader.download.return_value = True
        mock_downloader.metadata_received = False

        with patch.object(manager, "get_downloader", return_value=mock_downloader):
            result = manager.download_dataset(
                sample_dataset, str(temp_dir / "nonexistent"), dry_run=True
            )
            assert result is True
            mock_downloader.prepare.assert_not_called()
            mock_downloader.download.assert_called_once_with(True)

    def test_download_dataset_prepare_failure(self, sample_dataset, temp_dir):
        """Test dataset download with prepare failure."""
        manager = DownloadManager()
        mock_downloader = MagicMock()
        mock_downloader.prepare.return_value = False

        with patch.object(manager, "get_downloader", return_value=mock_downloader):
            result = manager.download_dataset(sample_dataset, str(temp_dir))
            assert result is False
            mock_downloader.prepare.assert_called_once()
            mock_downloader.download.assert_not_called()

    def test_try_fallback_download_calls_prepare_and_downloads(self, temp_dir):
        """Test fallback download creates target_path via prepare()."""
        dataset = {
            "name": "Test",
            "download_method": "unknown",
            "source": {"type": "http", "urls": ["https://example.com/test.tar.gz"]},
        }
        target = temp_dir / "nested_fallback"
        manager = DownloadManager()

        mock_response = MagicMock()
        mock_response.headers = {"content-length": "4"}
        mock_response.iter_content.return_value = [b"data"]

        with (
            patch("requests.get", return_value=mock_response),
            patch("neurodatahub.downloader.check_available_space", return_value=True),
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_success"),
            patch("tqdm.tqdm") as mock_tqdm,
        ):
            mock_tqdm.return_value.__enter__.return_value = MagicMock()
            result = manager._try_fallback_download(dataset, str(target))
            assert result is True
            assert (target / "test.tar.gz").exists()

    def test_try_fallback_download_no_url(self, temp_dir):
        """Test fallback download with no URL."""
        dataset = {"name": "Test", "base_command": "some command without url"}
        manager = DownloadManager()

        with (
            patch("neurodatahub.downloader.display_info"),
            patch("neurodatahub.downloader.display_error"),
        ):
            assert manager._try_fallback_download(dataset, str(temp_dir)) is False
