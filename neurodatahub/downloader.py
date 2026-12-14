"""Download functionality with multiple backends."""

import re
import shlex
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Type

import requests
from rich.console import Console
from tqdm import tqdm

from .logging_config import get_download_logger
from .utils import (
    check_available_space,
    check_dependency,
    display_error,
    display_info,
    display_success,
    display_warning,
    has_aws_credentials,
    run_command,
    validate_path,
)

console = Console()


class BaseDownloader:
    """Base class for all downloaders."""

    def __init__(self, dataset: Dict[str, Any], target_path: str):
        self.dataset = dataset
        self.target_path = Path(target_path)
        self.dataset_name = dataset.get("name", "Unknown Dataset")
        self.dataset_size = dataset.get("size", "Unknown")
        self.dataset_id = dataset.get("id", "unknown")
        self.metadata_path = self.target_path / "metadata"
        self.metadata_received = False

        # Get download logger (configured by CLI for real downloads)
        self.logger = get_download_logger(self.dataset_id)

    def describe_commands(self) -> List[str]:
        """Return human-readable commands that this downloader would execute."""
        return []

    def _download_metadata_from_urls(self, metadata_urls: List[str]) -> bool:
        """Download external metadata files into target_path/metadata/."""
        if not metadata_urls:
            return True

        try:
            self.metadata_path.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            self.logger.error(f"Failed to create metadata directory: {e}")
            display_warning(f"Could not create metadata directory: {e}")
            return False

        self.logger.info(f"Starting metadata download from {len(metadata_urls)} URLs")
        display_info("Downloading metadata files...")
        success_count = 0

        for url in metadata_urls:
            filename = url.split("/")[-1] or "metadata_file"
            try:
                filepath = self.metadata_path / filename

                self.logger.debug(f"Downloading metadata file: {filename} from {url}")
                display_info(f"Downloading {filename}...")
                response = requests.get(url, stream=True, timeout=30)
                response.raise_for_status()

                with open(filepath, "wb") as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)

                self.logger.info(f"Metadata file downloaded successfully: {filename}")
                display_success(f"  ✓ {filename} downloaded to metadata/")
                success_count += 1

            except requests.exceptions.Timeout as e:
                self.logger.error(f"Metadata download timeout for {url}: {e}")
                display_warning(f"  Could not download {filename}: timeout")
            except requests.exceptions.HTTPError as e:
                status = e.response.status_code if e.response is not None else "unknown"
                self.logger.error(f"Metadata download HTTP error for {url}: {status}")
                display_warning(f"  Could not download {filename}: HTTP {status}")
            except Exception as e:
                self.logger.error(
                    f"Metadata download failed for {url}: {type(e).__name__}: {e}"
                )
                display_warning(f"  Could not download {filename}: {e}")

        self.logger.info(
            f"Metadata download complete: "
            f"{success_count}/{len(metadata_urls)} files succeeded"
        )
        if success_count > 0:
            display_success(
                f"Downloaded {success_count}/{len(metadata_urls)} metadata files"
            )
            return True
        return False

    def prepare(self) -> bool:
        """Prepare for download (validate path and check available disk space)."""
        if not validate_path(str(self.target_path)):
            return False

        if not check_available_space(str(self.target_path), self.dataset_size):
            return False

        return True

    def download(self, dry_run: bool = False) -> bool:
        """Execute the download. Should be implemented by subclasses."""
        raise NotImplementedError

    def cleanup(self) -> None:
        """Cleanup after download (optional)."""
        pass


class AwsS3Downloader(BaseDownloader):
    """Downloader for AWS S3 datasets (INDI, OpenNeuro, HCP)."""

    def __init__(self, dataset: Dict[str, Any], target_path: str):
        super().__init__(dataset, target_path)
        self.requires_credentials = dataset.get("download_method") == "aws_credentials"
        self.category = dataset.get("category", "").lower()
        source = dataset.get("source", {})
        self.source: Dict[str, Any] = source if isinstance(source, dict) else {}
        self.is_openneuro = (
            self.category == "openneuro" or self.source.get("type") == "openneuro"
        )

    def _build_sync_command(self) -> Optional[List[str]]:
        """Build aws s3 sync argv list from structured source or legacy command."""
        source_type = self.source.get("type")

        if source_type == "openneuro":
            accession = self.source.get("accession") or self.dataset.get("openneuro_id")
            if not accession:
                return None
            uri = f"s3://openneuro.org/{accession}"
            no_sign_request = True
            include_patterns = self.source.get("include", [])
        elif source_type == "s3":
            s3_uri = self.source.get("uri")
            if not s3_uri:
                return None
            uri = str(s3_uri)
            no_sign_request = self.source.get(
                "no_sign_request", not self.requires_credentials
            )
            include_patterns = self.source.get("include", [])
        else:
            legacy_cmd = self.dataset.get("base_command", "")
            if not legacy_cmd:
                return None
            parts = shlex.split(legacy_cmd)
            return [str(self.target_path) if part == "." else part for part in parts]

        cmd: List[str] = ["aws", "s3", "sync"]
        if no_sign_request:
            cmd.append("--no-sign-request")
        cmd.extend([uri, str(self.target_path)])

        if include_patterns:
            cmd.extend(["--exclude", "*"])
            for pattern in include_patterns:
                cmd.extend(["--include", pattern])

        return cmd

    def describe_commands(self) -> List[str]:
        """Return the AWS S3 command that will be executed."""
        cmd = self._build_sync_command()
        if not cmd:
            return []
        return [shlex.join(cmd)]

    def prepare(self) -> bool:
        if not super().prepare():
            return False

        if not check_dependency("aws"):
            display_error(
                "AWS CLI is not installed",
                "Install with: pip install awscli OR "
                "conda install -c conda-forge awscli",
            )
            return False

        if self.requires_credentials and not has_aws_credentials():
            display_error(
                "AWS credentials not configured",
                "Run 'aws configure' to set up your credentials",
            )
            return False

        return True

    def download(self, dry_run: bool = False) -> bool:
        cmd = self._build_sync_command()
        if not cmd:
            self.logger.error("No valid S3 source configured for this dataset")
            display_error("No valid S3 source configured for this dataset")
            return False

        cmd_display = shlex.join(cmd)

        if dry_run:
            self.logger.info(f"Dry run mode - would execute: {cmd_display}")
            display_info(f"Would run: {cmd_display}")
            display_info(f"Files would be downloaded to: {self.target_path}")
            return True

        self.logger.info(
            f"Starting AWS S3 download for {self.dataset_name} (ID: {self.dataset_id})"
        )
        self.logger.info(f"Target path: {self.target_path}")
        self.logger.debug(f"AWS command: {cmd_display}")
        display_info(f"Starting download of {self.dataset_name}")
        display_info(f"Files will be saved to: {self.target_path}")
        display_info(f"Command: {cmd_display}")

        start_time = time.time()
        returncode, _, stderr = run_command(cmd, capture_output=False)

        if returncode != 0:
            self.logger.error(f"AWS S3 download failed with exit code {returncode}")
            if stderr:
                self.logger.error(f"Error output: {stderr}")
            display_error(f"Download failed with exit code {returncode}")
            if stderr:
                console.print(f"[red]Error output:[/red] {stderr}")
            return False

        # Guard against silent empty S3 syncs (aws s3 sync exits 0 on missing prefix)
        downloaded_files = self.target_path.exists() and any(
            p.is_file() for p in self.target_path.rglob("*")
        )
        if not downloaded_files:
            self.logger.error(
                f"AWS S3 sync exited 0 but downloaded 0 files to {self.target_path}"
            )
            display_error(
                "Download completed with 0 files — "
                "the remote S3 prefix may be empty or unreachable"
            )
            return False

        elapsed = time.time() - start_time
        self.logger.info(
            f"AWS S3 download completed successfully in {elapsed:.1f} seconds"
        )
        display_success(f"Download completed in {elapsed:.1f} seconds")

        metadata_urls = self.dataset.get("metadata_urls", [])
        if metadata_urls:
            self.logger.info("Attempting to download metadata from URLs")
            self.metadata_received = self._download_metadata_from_urls(metadata_urls)
            status_label = "succeeded" if self.metadata_received else "failed"
            self.logger.info(f"Metadata download from URLs: {status_label}")
        elif self.is_openneuro:
            self.metadata_received = any(
                (self.target_path / fname).exists()
                for fname in (
                    "dataset_description.json",
                    "participants.tsv",
                    "participants.json",
                )
            )
        elif self.dataset.get("metadata_note"):
            self.metadata_received = True

        return True


class Aria2cDownloader(BaseDownloader):
    """Downloader using aria2c for fast parallel HTTP downloads."""

    def __init__(self, dataset: Dict[str, Any], target_path: str):
        super().__init__(dataset, target_path)
        source = dataset.get("source", {})
        self.source: Dict[str, Any] = source if isinstance(source, dict) else {}

    def _get_urls(self) -> List[str]:
        """Extract HTTP download URLs from structured source or legacy command."""
        if self.source.get("type") == "http":
            urls = self.source.get("urls", [])
            if isinstance(urls, list):
                return [u for u in urls if isinstance(u, str) and u]

        legacy_urls = self.dataset.get("urls", [])
        if isinstance(legacy_urls, list) and legacy_urls:
            return [u for u in legacy_urls if isinstance(u, str) and u]

        legacy_cmd = self.dataset.get("base_command", "")
        if legacy_cmd:
            return re.findall(r"https?://[^\s\"']+", legacy_cmd)

        return []

    def _build_command(self, url: str) -> List[str]:
        """Build aria2c argv list for a single URL."""
        return [
            "aria2c",
            "-x",
            "10",
            "-j",
            "10",
            "-s",
            "10",
            "--continue=true",
            "--dir",
            str(self.target_path),
            url,
        ]

    def describe_commands(self) -> List[str]:
        """Return aria2c commands that will be executed."""
        return [shlex.join(self._build_command(url)) for url in self._get_urls()]

    def prepare(self) -> bool:
        if not super().prepare():
            return False

        if not check_dependency("aria2c"):
            display_error(
                "aria2c is not installed",
                "Install with: brew install aria2 OR apt-get install aria2 "
                "OR conda install -c conda-forge aria2",
            )
            return False

        return True

    def download(self, dry_run: bool = False) -> bool:
        urls = self._get_urls()
        if not urls:
            self.logger.error("No download URLs configured for this dataset")
            display_error("No download URLs configured for this dataset")
            return False

        if dry_run:
            for cmd_str in self.describe_commands():
                display_info(f"Would run: {cmd_str}")
            display_info(f"Files would be downloaded to: {self.target_path}")
            return True

        display_info(f"Starting download of {self.dataset_name}")
        display_info(f"Files will be saved to: {self.target_path}")

        start_time = time.time()
        for i, url in enumerate(urls, 1):
            if len(urls) > 1:
                display_info(f"Downloading file {i}/{len(urls)}: {url}")
            cmd = self._build_command(url)
            self.logger.info(f"Running aria2c ({i}/{len(urls)}): {url}")
            returncode, _, stderr = run_command(cmd, capture_output=False)
            if returncode != 0:
                self.logger.error(
                    f"aria2c failed for {url} with exit code {returncode}"
                )
                display_error(f"Download failed with exit code {returncode}")
                if stderr:
                    console.print(f"[red]Error output:[/red] {stderr}")
                return False

        elapsed = time.time() - start_time
        self.logger.info(f"aria2c download completed in {elapsed:.1f} seconds")
        display_success(f"Download completed in {elapsed:.1f} seconds")

        metadata_urls = self.dataset.get("metadata_urls", [])
        if metadata_urls:
            self.metadata_received = self._download_metadata_from_urls(metadata_urls)

        return True


class DataladDownloader(BaseDownloader):
    """Downloader for DataLad/Git-based datasets (RBC and OpenNeuro BIDS)."""

    def __init__(self, dataset: Dict[str, Any], target_path: str):
        super().__init__(dataset, target_path)
        source = dataset.get("source", {})
        self.source: Dict[str, Any] = source if isinstance(source, dict) else {}
        self.repository = self.source.get("repository") or dataset.get("repository", "")
        self.category = dataset.get("category", "").lower()
        self.is_openneuro = (
            self.category == "openneuro" or "openneuro" in self.repository.lower()
        )

    def describe_commands(self) -> List[str]:
        """Return DataLad commands that will be executed."""
        if not self.repository:
            return []
        return [
            shlex.join(["datalad", "clone", self.repository, str(self.target_path)]),
            shlex.join(["datalad", "get", "."]),
        ]

    def prepare(self) -> bool:
        if not super().prepare():
            return False

        missing_deps = []
        if not check_dependency("git"):
            missing_deps.append("git")
        if not check_dependency("datalad"):
            missing_deps.append("datalad")

        if missing_deps:
            display_error(
                f"Missing dependencies: {', '.join(missing_deps)}",
                "Install git from https://git-scm.com/ and "
                "datalad with: pip install datalad",
            )
            return False

        return True

    def download(self, dry_run: bool = False) -> bool:
        if not self.repository:
            display_error("No repository URL configured for this dataset")
            return False

        if dry_run:
            display_info("Would execute the following commands:")
            for cmd in self.describe_commands():
                display_info(f"  {cmd}")
            return True

        display_info(f"Starting DataLad download of {self.dataset_name}")
        display_info(f"Repository: {self.repository}")
        display_info(f"Target location: {self.target_path}")

        try:
            already_cloned = (self.target_path / ".datalad").exists() or (
                self.target_path / ".git"
            ).exists()

            if not already_cloned:
                clone_cmd = ["datalad", "clone", self.repository, str(self.target_path)]
                display_info(f"Cloning dataset: {shlex.join(clone_cmd)}")
                returncode, _, stderr = run_command(clone_cmd, capture_output=False)
                if returncode != 0:
                    display_error(f"Command failed: {shlex.join(clone_cmd)}")
                    if stderr:
                        console.print(f"[red]Error output:[/red] {stderr}")
                    return False

            get_cmd = ["datalad", "get", "."]
            display_info(f"Fetching dataset contents: {shlex.join(get_cmd)}")
            returncode, _, stderr = run_command(
                get_cmd, cwd=str(self.target_path), capture_output=False
            )
            if returncode != 0:
                display_error(f"Command failed: {shlex.join(get_cmd)}")
                if stderr:
                    console.print(f"[red]Error output:[/red] {stderr}")
                return False

            # Ensure BIDS/RBC metadata files are fetched in-place (preserve BIDS root)
            if self.is_openneuro:
                self.metadata_received = self._fetch_metadata_in_place(
                    [
                        "dataset_description.json",
                        "participants.json",
                        "participants.tsv",
                    ]
                )

            metadata_files = self.dataset.get("metadata_files", [])
            if metadata_files:
                self.metadata_received = self._fetch_metadata_in_place(metadata_files)

            display_success("DataLad download completed successfully")
            return True

        except Exception as e:
            display_error(f"Download failed: {e}")
            return False

    def _fetch_metadata_in_place(self, metadata_files: List[str]) -> bool:
        """Fetch metadata files in-place via datalad get to keep the BIDS root."""
        display_info("Fetching dataset metadata files in-place...")
        fetched_any = False

        for metadata_file in metadata_files:
            get_cmd = ["datalad", "get", metadata_file]
            returncode, _, _ = run_command(
                get_cmd, cwd=str(self.target_path), capture_output=True
            )
            if returncode == 0 and (self.target_path / metadata_file).exists():
                display_success(f"  ✓ {metadata_file} ready")
                fetched_any = True
            else:
                display_warning(
                    f"  {metadata_file} not available (may not exist in this dataset)"
                )

        return fetched_any


class RequestsDownloader(BaseDownloader):
    """Fallback downloader using Python requests."""

    def __init__(self, dataset: Dict[str, Any], target_path: str, url: str):
        super().__init__(dataset, target_path)
        self.url = url

    def describe_commands(self) -> List[str]:
        return [f"HTTP GET {self.url}"]

    def download(self, dry_run: bool = False) -> bool:
        if dry_run:
            display_info(f"Would download from: {self.url}")
            display_info(f"Would save to: {self.target_path}")
            return True

        try:
            display_info(f"Downloading {self.dataset_name} from {self.url}")

            response = requests.get(self.url, stream=True, timeout=30)
            response.raise_for_status()

            filename = (
                self.url.rstrip("/").split("/")[-1]
                or f"{self.dataset_name.lower()}.tar.gz"
            )
            filepath = self.target_path / filename

            total_size = int(response.headers.get("content-length", 0))

            with open(filepath, "wb") as f:
                if total_size > 0:
                    with tqdm(
                        total=total_size, unit="B", unit_scale=True, desc=filename
                    ) as pbar:
                        for chunk in response.iter_content(chunk_size=8192):
                            if chunk:
                                f.write(chunk)
                                pbar.update(len(chunk))
                else:
                    for chunk in response.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)

            display_success(f"Downloaded to {filepath}")
            return True

        except Exception as e:
            display_error(f"Download failed: {e}")
            return False


class DownloadManager:
    """Manages the download process for different dataset types."""

    def __init__(self) -> None:
        self.downloaders: Dict[str, Type[BaseDownloader]] = {
            "aws_s3": AwsS3Downloader,
            "aws_credentials": AwsS3Downloader,
            "aria2c": Aria2cDownloader,
            "datalad": DataladDownloader,
        }
        self.last_metadata_received: bool = False

    def get_downloader(
        self, dataset: Dict[str, Any], target_path: str
    ) -> Optional[BaseDownloader]:
        """Get the appropriate downloader for a dataset."""
        download_method = dataset.get("download_method", "requests")

        if download_method in self.downloaders:
            return self.downloaders[download_method](dataset, target_path)
        elif download_method == "ida_loni":
            display_error(
                "IDA-LONI downloads require interactive authentication. "
                "Use 'neurodatahub pull' with the dataset ID."
            )
            return None
        elif download_method == "special":
            display_error(
                "This dataset requires a special download procedure. "
                "Please check the dataset documentation."
            )
            return None
        else:
            display_warning(
                f"Unknown download method '{download_method}', "
                "will try fallback methods"
            )
            return None

    def download_dataset(
        self, dataset: Dict[str, Any], target_path: str, dry_run: bool = False
    ) -> bool:
        """Download a dataset using the appropriate method."""
        self.last_metadata_received = False
        downloader = self.get_downloader(dataset, target_path)

        if not downloader:
            return self._try_fallback_download(dataset, target_path, dry_run)

        if not dry_run and not downloader.prepare():
            return False

        try:
            success = downloader.download(dry_run)
            self.last_metadata_received = downloader.metadata_received
            downloader.cleanup()
            return success
        except Exception as e:
            display_error(f"Download failed: {e}")
            downloader.cleanup()
            return False

    def _try_fallback_download(
        self, dataset: Dict[str, Any], target_path: str, dry_run: bool = False
    ) -> bool:
        """Try fallback download methods when primary method has no backend."""
        display_info("Attempting fallback download methods...")

        urls: List[str] = []
        source = dataset.get("source", {})
        if isinstance(source, dict):
            if isinstance(source.get("urls"), list):
                urls = [u for u in source["urls"] if isinstance(u, str)]
            elif isinstance(source.get("url"), str):
                urls = [source["url"]]

        if not urls:
            base_command = dataset.get("base_command", "")
            if "http" in base_command:
                urls = re.findall(r"https?://[^\s]+", base_command)

        if urls:
            downloader = RequestsDownloader(dataset, target_path, urls[0])
            if not dry_run and not downloader.prepare():
                return False
            success = downloader.download(dry_run)
            self.last_metadata_received = downloader.metadata_received
            return success

        display_error("No suitable download method available for this dataset")
        return False


# Global download manager instance
download_manager = DownloadManager()
