"""End-to-end IXI T1w pipeline: Nipoppy init, download, Clinica BIDS, and curation."""

import importlib.util
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any, Dict, List, Union

import requests

from .utils import check_dependency, display_info, display_success

IXI_DATASET_ID = "IXI"
IXI_SESSION_ID = "M000"  # Clinica's ixi-to-bids hardcodes session "ses-M000".
IXI_TAR_FILENAME = "IXI-T1.tar"
IXI_CLINICAL_FILENAME = "IXI.xls"
IXI_T1_URL = "https://biomedic.doc.ic.ac.uk/brain-development/downloads/IXI/IXI-T1.tar"
IXI_XLS_URL = "https://biomedic.doc.ic.ac.uk/brain-development/downloads/IXI/IXI.xls"
PIPELINE_INSTALL_COMMAND = 'pip install "neurodatahub-cli[pipeline]"'


class PipelineError(Exception):
    """Raised when an end-to-end curation/BIDS pipeline step fails."""


class DownloadError(PipelineError):
    """Raised when a pipeline download fails."""


class DependencyError(PipelineError):
    """Raised when a required external pipeline dependency is missing."""

    def __init__(self, dependency: str, suggestion: str = "") -> None:
        self.dependency = dependency
        self.suggestion = suggestion
        message = f"Required dependency '{dependency}' not found"
        if suggestion:
            message += f". {suggestion}"
        super().__init__(message)


def require_pipeline_deps() -> None:
    """Check that optional Nipoppy and Clinica dependencies are installed."""
    missing: List[str] = []
    if importlib.util.find_spec("nipoppy") is None:
        missing.append("nipoppy")
    if shutil.which("clinica") is None:
        missing.append("clinica")
    if missing:
        raise DependencyError(
            ", ".join(missing),
            suggestion=(
                f"Install with: {PIPELINE_INSTALL_COMMAND} "
                "(requires Python 3.10-3.13)"
            ),
        )


def _download_with_requests(url: str, dest: Path) -> None:
    """Stream-download a URL to ``dest`` atomically using a temporary .part file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(dest.name + ".part")
    try:
        response = requests.get(url, stream=True, timeout=60)
        response.raise_for_status()
        with open(tmp_path, "wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 64):
                if chunk:
                    handle.write(chunk)
        tmp_path.replace(dest)
    except requests.RequestException as exc:
        if tmp_path.exists():
            tmp_path.unlink()
        raise DownloadError(f"Failed downloading {url}: {exc}") from exc


def download_ixi(study_dir: Union[str, Path]) -> None:
    """Download ``IXI-T1.tar`` and ``IXI.xls`` into Nipoppy's sourcedata folders."""
    from nipoppy.layout import DatasetLayout

    layout = DatasetLayout(Path(study_dir))
    tar_path = Path(layout.dpath_downloads) / IXI_TAR_FILENAME
    xls_path = Path(layout.dpath_src_tabular) / IXI_CLINICAL_FILENAME

    if not tar_path.exists():
        display_info(f"Downloading {IXI_TAR_FILENAME} to {tar_path.parent}...")
        tar_path.parent.mkdir(parents=True, exist_ok=True)
        if check_dependency("aria2c"):
            cmd = [
                "aria2c",
                "-c",
                "-x",
                "10",
                "-j",
                "10",
                "-s",
                "10",
                "--dir",
                str(tar_path.parent),
                "--out",
                tar_path.name,
                IXI_T1_URL,
            ]
            if subprocess.run(cmd, check=False).returncode != 0:
                raise DownloadError(f"aria2c failed downloading {IXI_T1_URL}")
        else:
            _download_with_requests(IXI_T1_URL, tar_path)
        display_success(f"Downloaded {tar_path}")

    if not xls_path.exists():
        display_info(f"Downloading {IXI_CLINICAL_FILENAME} to {xls_path.parent}...")
        _download_with_requests(IXI_XLS_URL, xls_path)
        display_success(f"Downloaded {xls_path}")


def extract_ixi_tar(tar_path: Union[str, Path], scratch_dir: Union[str, Path]) -> Path:
    """Extract ``IXI-T1.tar`` into ``<scratch_dir>/ixi_raw/IXI-T1/``."""
    archive = Path(tar_path)
    if not archive.is_file():
        raise PipelineError(f"IXI archive not found: {archive}")

    raw_dir = Path(scratch_dir) / "ixi_raw"
    modality_dir = raw_dir / "IXI-T1"
    if modality_dir.exists():
        shutil.rmtree(modality_dir)
    modality_dir.mkdir(parents=True, exist_ok=True)

    try:
        dest_root = modality_dir.resolve()
        with tarfile.open(archive, "r:*") as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(modality_dir, filter="data")
            else:
                safe_members = []
                for member in tar.getmembers():
                    if member.issym() or member.islnk():
                        raise PipelineError(
                            f"Unsafe link in IXI archive: {member.name}"
                        )
                    target = (dest_root / member.name).resolve()
                    try:
                        target.relative_to(dest_root)
                    except ValueError as exc:
                        raise PipelineError(
                            f"Unsafe path in IXI archive: {member.name}"
                        ) from exc
                    safe_members.append(member)
                tar.extractall(modality_dir, members=safe_members)  # nosec B202
    except (tarfile.TarError, OSError) as exc:
        raise PipelineError(f"Failed to extract IXI archive {archive}: {exc}") from exc

    return raw_dir


def run_clinica_ixi_to_bids(raw_dir: Path, bids_dir: Path, clinical_dir: Path) -> None:
    """Run ``clinica convert ixi-to-bids`` directly to populate ``bids_dir``."""
    cmd = [
        "clinica",
        "convert",
        "ixi-to-bids",
        str(raw_dir),
        str(bids_dir),
        str(clinical_dir),
    ]
    display_info(f"Running: {' '.join(cmd)}")
    result = subprocess.run(
        cmd,
        cwd=str(raw_dir),  # Keep Nipype's pypeline.log inside scratch/ixi_raw.
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        details = (result.stderr or result.stdout or "").strip()
        raise PipelineError(
            f"Clinica ixi-to-bids failed (exit {result.returncode}): {details}"
        )

    # Nipoppy init writes bids/README.md and Clinica writes bids/README;
    # having both causes BIDS validator error MULTIPLE_README_FILES.
    if (bids_dir / "README").exists() and (bids_dir / "README.md").exists():
        (bids_dir / "README.md").unlink()


# Note: Manual manifest generation from bids/ is a temporary bridge until
# Nipoppy's auto-manifest PR lands.
def update_nipoppy_from_bids(study_dir: Path) -> Any:
    """Write ``manifest.tsv`` from ``bids/`` and update Nipoppy curation status."""
    from nipoppy.layout import DatasetLayout
    from nipoppy.tabular.manifest import Manifest
    from nipoppy.workflows.dataset_status import StatusWorkflow
    from nipoppy.workflows.track_curation import TrackCurationWorkflow

    layout = DatasetLayout(study_dir)
    rows: Dict[str, List[Any]] = {
        Manifest.col_participant_id: [],
        Manifest.col_visit_id: [],
        Manifest.col_session_id: [],
        Manifest.col_datatype: [],
    }

    for sub_dir in sorted(Path(layout.dpath_bids).glob("sub-*")):
        if not sub_dir.is_dir():
            continue
        participant_id = sub_dir.name[len("sub-") :]
        for ses_dir in sorted(sub_dir.glob("ses-*")):
            if not ses_dir.is_dir():
                continue
            session_id = ses_dir.name[len("ses-") :]
            datatypes = sorted(
                d.name for d in ses_dir.iterdir() if d.is_dir() and any(d.iterdir())
            )
            if datatypes:
                rows[Manifest.col_participant_id].append(participant_id)
                rows[Manifest.col_visit_id].append(session_id)
                rows[Manifest.col_session_id].append(session_id)
                rows[Manifest.col_datatype].append(datatypes)

    if not rows[Manifest.col_participant_id]:
        raise PipelineError(f"No BIDS subjects found in {layout.dpath_bids}")

    Manifest(rows).validate().save_with_backup(layout.fpath_manifest)
    TrackCurationWorkflow(dpath_root=study_dir).run()
    return StatusWorkflow(dpath_root=study_dir).run_main()


def bidsify_ixi_study(study_dir: Union[str, Path], delete_archive: bool = False) -> Any:
    """Convert downloaded IXI data in a Nipoppy study to BIDS and update status."""
    require_pipeline_deps()
    from nipoppy.layout import DatasetLayout

    root = Path(study_dir).resolve()
    if not (root / ".nipoppy").exists():
        raise PipelineError(f"Not a Nipoppy study (missing .nipoppy directory): {root}")
    layout = DatasetLayout(root)
    tar_path = Path(layout.dpath_downloads) / IXI_TAR_FILENAME
    clinical_dir = Path(layout.dpath_src_tabular)

    if not (clinical_dir / IXI_CLINICAL_FILENAME).is_file():
        raise PipelineError(
            f"Clinical file not found: {clinical_dir / IXI_CLINICAL_FILENAME}"
        )

    raw_dir = extract_ixi_tar(tar_path, layout.dpath_scratch)
    run_clinica_ixi_to_bids(raw_dir, Path(layout.dpath_bids), clinical_dir)
    status_df = update_nipoppy_from_bids(root)

    if delete_archive and tar_path.exists():
        tar_path.unlink()
        display_info(f"Deleted {tar_path}")

    return status_df


def run_ixi_pipeline(study_dir: Union[str, Path], delete_archive: bool = False) -> Any:
    """End-to-end IXI pipeline: Nipoppy init -> download -> Clinica BIDS -> status."""
    require_pipeline_deps()
    from nipoppy.workflows.dataset_init import InitWorkflow

    root = Path(study_dir).resolve()
    if not (root / ".nipoppy").exists():
        InitWorkflow(dpath_root=root).run()

    download_ixi(root)
    return bidsify_ixi_study(root, delete_archive=delete_archive)
