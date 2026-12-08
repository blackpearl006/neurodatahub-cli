"""End-to-end IXI T1w pipeline: Nipoppy study init, download, Clinica BIDS, and curation.

Pipeline stages for a study directory ``<study>``:
    1. Initialize (or reuse) a Nipoppy study via ``InitWorkflow``.
    2. Download ``IXI-T1.tar`` -> ``<study>/sourcedata/imaging/downloads/``
       and ``IXI.xls`` -> ``<study>/sourcedata/tabular/``.
    3. Safely extract ``IXI-T1.tar`` -> ``<study>/scratch/ixi_raw/IXI-T1/``
       while keeping exact original filenames required by Clinica.
    4. Run ``clinica convert ixi-to-bids`` -> ``<study>/bids/sub-IXI*/ses-M000/anat/``.
    5. Generate ``<study>/manifest.tsv`` from the converted BIDS tree so participant
       and session IDs match Nipoppy's expectations (``IXI###`` / ``M000``).
    6. Run Nipoppy ``TrackCurationWorkflow`` and ``StatusWorkflow`` so
       ``nipoppy status`` reports all subjects as BIDSified.

All Nipoppy imports are lazy so the core ``neurodatahub-cli`` package continues
to run on Python 3.8+ without installing the optional ``[pipeline]`` extra.
"""

import importlib.util
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import requests
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from .exceptions import DependencyError, DownloadError, PipelineError
from .utils import (
    check_dependency,
    display_info,
    display_success,
    display_warning,
)

IXI_DATASET_ID = "IXI"
IXI_SESSION_ID = "M000"  # Clinica's ixi-to-bids hardcodes session "ses-M000".
IXI_TAR_FILENAME = "IXI-T1.tar"
IXI_CLINICAL_FILENAME = "IXI.xls"
IXI_MODALITY_DIR = "IXI-T1"
IXI_RAW_SUBDIR = "ixi_raw"
IXI_DEFAULT_T1_URL = (
    "https://biomedic.doc.ic.ac.uk/brain-development/downloads/IXI/IXI-T1.tar"
)
IXI_DEFAULT_METADATA_URL = (
    "https://biomedic.doc.ic.ac.uk/brain-development/downloads/IXI/IXI.xls"
)
PIPELINE_INSTALL_COMMAND = 'pip install "neurodatahub-cli[pipeline]"'

_URL_PATTERN = re.compile(r"https?://\S+")


# ---------------------------------------------------------------------------
# 1. Dependencies & Nipoppy study layout
# ---------------------------------------------------------------------------


def check_pipeline_dependencies(
    require_nipoppy: bool = True,
    require_clinica: bool = True,
) -> List[str]:
    """Return the names of any missing optional pipeline tools."""
    missing: List[str] = []
    if require_nipoppy and importlib.util.find_spec("nipoppy") is None:
        missing.append("nipoppy")
    if require_clinica and shutil.which("clinica") is None:
        missing.append("clinica")
    return missing


def require_pipeline_dependencies(
    require_nipoppy: bool = True,
    require_clinica: bool = True,
) -> None:
    """Ensure required pipeline dependencies exist or raise an actionable error."""
    missing = check_pipeline_dependencies(
        require_nipoppy=require_nipoppy,
        require_clinica=require_clinica,
    )
    if missing:
        raise DependencyError(
            ", ".join(missing),
            suggestion=(
                f"Install the optional pipeline extra with: {PIPELINE_INSTALL_COMMAND} "
                "(requires Python 3.10-3.13)"
            ),
        )


def get_nipoppy_layout(study_dir: Union[str, Path]) -> Any:
    """Return Nipoppy's DatasetLayout so directory paths are never hardcoded."""
    require_pipeline_dependencies(require_nipoppy=True, require_clinica=False)
    from nipoppy.layout import DatasetLayout

    return DatasetLayout(Path(study_dir))


def is_nipoppy_study(study_dir: Union[str, Path]) -> bool:
    """Return True if ``study_dir`` already contains an initialized Nipoppy study."""
    root = Path(study_dir)
    return (root / ".nipoppy").exists() or (root / "global_config.json").exists()


def init_nipoppy_study(
    study_dir: Union[str, Path],
    dry_run: bool = False,
) -> Any:
    """Initialize a Nipoppy study at ``study_dir``, reusing it if already present."""
    require_pipeline_dependencies(require_nipoppy=True, require_clinica=False)
    root = Path(study_dir).resolve()
    layout = get_nipoppy_layout(root)

    if is_nipoppy_study(root):
        display_info(f"Reusing existing Nipoppy study at {root}")
        return layout

    if dry_run:
        display_info(f"[dry-run] Would initialize Nipoppy study at {root}")
        return layout

    from nipoppy.workflows.dataset_init import InitWorkflow

    display_info(f"Initializing Nipoppy study at {root}...")
    InitWorkflow(dpath_root=root, dry_run=False).run()
    display_success(f"Initialized Nipoppy study at {root}")
    return layout


# ---------------------------------------------------------------------------
# 2. Download IXI-T1.tar and IXI.xls into the Nipoppy layout
# ---------------------------------------------------------------------------


def _ensure_https(url: str) -> str:
    """Upgrade legacy http:// IXI URLs to https://."""
    if url.startswith("http://"):
        return "https://" + url[len("http://") :]
    return url


def get_ixi_urls(dataset: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """Resolve HTTPS URLs for ``IXI-T1.tar`` and ``IXI.xls``."""
    tar_url = IXI_DEFAULT_T1_URL
    clinical_url = IXI_DEFAULT_METADATA_URL

    if dataset:
        match = _URL_PATTERN.search(dataset.get("base_command", ""))
        if match:
            tar_url = _ensure_https(match.group(0))

        metadata_urls = dataset.get("metadata_urls") or []
        for url in metadata_urls:
            if url.endswith(IXI_CLINICAL_FILENAME):
                clinical_url = _ensure_https(url)
                break
        else:
            if metadata_urls:
                clinical_url = _ensure_https(metadata_urls[0])

    return tar_url, clinical_url


def _download_file_requests(url: str, destination: Path, label: str) -> Path:
    """Stream-download a URL to ``destination`` atomically using a ``.part`` file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = destination.with_suffix(destination.suffix + ".part")

    try:
        response = requests.get(url, stream=True, timeout=60)
        response.raise_for_status()
        total_size = int(response.headers.get("content-length", 0))

        with Progress(
            TextColumn("[bold blue]{task.description}"),
            BarColumn(),
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
        ) as progress:
            task_id = progress.add_task(
                label,
                total=total_size if total_size > 0 else None,
            )
            with open(tmp_path, "wb") as handle:
                for chunk in response.iter_content(chunk_size=1024 * 64):
                    if chunk:
                        handle.write(chunk)
                        progress.update(task_id, advance=len(chunk))

        tmp_path.replace(destination)
        return destination
    except Exception as exc:
        if tmp_path.exists():
            tmp_path.unlink()
        raise DownloadError(f"Failed to download {url}: {exc}") from exc


def _download_with_aria2c(url: str, destination: Path) -> Path:
    """Download a large archive with ``aria2c`` (parallel + resumable via ``-c``)."""
    destination.parent.mkdir(parents=True, exist_ok=True)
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
        str(destination.parent),
        "--out",
        destination.name,
        url,
    ]
    result = subprocess.run(cmd, check=False)
    if result.returncode != 0:
        raise DownloadError(
            f"aria2c failed downloading {url} with exit code {result.returncode}"
        )
    return destination


def _is_nonempty_file(path: Path) -> bool:
    """Return True if ``path`` exists as a file with at least one byte."""
    return path.is_file() and path.stat().st_size > 0


def download_ixi_inputs(
    study_dir: Union[str, Path],
    dataset: Optional[Dict[str, Any]] = None,
    force_download: bool = False,
    dry_run: bool = False,
) -> Tuple[Path, Path]:
    """Download ``IXI-T1.tar`` and ``IXI.xls`` into Nipoppy's sourcedata folders."""
    layout = get_nipoppy_layout(study_dir)
    tar_url, clinical_url = get_ixi_urls(dataset)

    tar_path = Path(layout.dpath_downloads) / IXI_TAR_FILENAME
    clinical_path = Path(layout.dpath_src_tabular) / IXI_CLINICAL_FILENAME

    if dry_run:
        display_info(f"[dry-run] Would download {tar_url} -> {tar_path}")
        display_info(f"[dry-run] Would download {clinical_url} -> {clinical_path}")
        return tar_path, clinical_path

    if _is_nonempty_file(tar_path) and not force_download:
        display_info(f"Using existing archive at {tar_path}")
    else:
        display_info(f"Downloading {IXI_TAR_FILENAME} to {tar_path.parent}...")
        if check_dependency("aria2c"):
            _download_with_aria2c(tar_url, tar_path)
        else:
            display_warning(
                "aria2c not found; falling back to Python HTTP download (slower)."
            )
            _download_file_requests(tar_url, tar_path, label=IXI_TAR_FILENAME)
        display_success(f"Downloaded {tar_path}")

    if _is_nonempty_file(clinical_path) and not force_download:
        display_info(f"Using existing clinical metadata at {clinical_path}")
    else:
        display_info(
            f"Downloading {IXI_CLINICAL_FILENAME} to {clinical_path.parent}..."
        )
        _download_file_requests(
            clinical_url, clinical_path, label=IXI_CLINICAL_FILENAME
        )
        display_success(f"Downloaded {clinical_path}")

    return tar_path, clinical_path


# ---------------------------------------------------------------------------
# 3. Safe tar extraction (preserving Clinica's expected IXI-T1/ layout)
# ---------------------------------------------------------------------------


def _normalize_ixi_member_relpath(
    member_name: str,
    modality_dir_name: str,
) -> Optional[Path]:
    """Validate and normalize a tar member path for extraction into ``IXI-T1/``.

    The official ``IXI-T1.tar`` stores ``.nii.gz`` files flat at the archive root,
    while some re-packed archives wrap them in ``IXI-T1/``. Both layouts are
    normalized into ``<modality_dir_name>/<filename>`` without double-nesting.
    """
    raw_path = Path(member_name)
    if raw_path.is_absolute() or ".." in raw_path.parts:
        raise PipelineError(f"Unsafe path in archive: {member_name!r}")

    parts = [part for part in raw_path.parts if part not in ("", ".")]
    if not parts:
        return None

    # Skip macOS metadata artifacts if present in re-packed archives.
    if parts[0] == "__MACOSX" or parts[-1].startswith("._"):
        return None

    if parts[0] == modality_dir_name:
        parts = parts[1:]

    return Path(*parts) if parts else None


def extract_ixi_tar(
    tar_path: Union[str, Path],
    scratch_dir: Union[str, Path],
    modality_dir_name: str = IXI_MODALITY_DIR,
) -> Path:
    """Safely extract ``IXI-T1.tar`` into ``<scratch_dir>/ixi_raw/IXI-T1/``.

    Returns the parent ``<scratch_dir>/ixi_raw`` directory expected as the
    first positional argument to ``clinica convert ixi-to-bids``.
    """
    archive_path = Path(tar_path)
    if not archive_path.is_file():
        raise PipelineError(f"IXI archive not found: {archive_path}")

    raw_dir = Path(scratch_dir) / IXI_RAW_SUBDIR
    modality_dir = raw_dir / modality_dir_name

    # Start clean so leftover files from a previous run cannot pollute Clinica.
    if modality_dir.exists():
        shutil.rmtree(modality_dir)
    modality_dir.mkdir(parents=True, exist_ok=True)

    extracted_count = 0
    resolved_target = modality_dir.resolve()

    try:
        with tarfile.open(archive_path, "r:*") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                rel_path = _normalize_ixi_member_relpath(member.name, modality_dir_name)
                if rel_path is None:
                    continue

                dest_path = (modality_dir / rel_path).resolve()
                try:
                    dest_path.relative_to(resolved_target)
                except ValueError as exc:
                    raise PipelineError(
                        f"Archive member escapes destination: {member.name!r}"
                    ) from exc

                dest_path.parent.mkdir(parents=True, exist_ok=True)
                src_stream = tar.extractfile(member)
                if src_stream is None:
                    continue
                with src_stream, open(dest_path, "wb") as dst_stream:
                    shutil.copyfileobj(src_stream, dst_stream)
                extracted_count += 1
    except tarfile.TarError as exc:
        raise PipelineError(f"Failed to extract archive {archive_path}: {exc}") from exc

    if extracted_count == 0:
        raise PipelineError(
            f"No files were extracted from {archive_path}. "
            "Archive may be empty or invalid."
        )

    display_success(f"Extracted {extracted_count} file(s) into {modality_dir}")
    return raw_dir


# ---------------------------------------------------------------------------
# 4. Direct Clinica IXI-to-BIDS conversion
# ---------------------------------------------------------------------------


def convert_ixi_to_bids(
    raw_dir: Union[str, Path],
    bids_dir: Union[str, Path],
    clinical_dir: Union[str, Path],
    subjects_list: Optional[Union[str, Path]] = None,
    dry_run: bool = False,
) -> Path:
    """Invoke ``clinica convert ixi-to-bids`` directly to populate ``bids_dir``."""
    require_pipeline_dependencies(require_nipoppy=False, require_clinica=True)

    raw_path = Path(raw_dir)
    bids_path = Path(bids_dir)
    clinical_path = Path(clinical_dir)

    if not dry_run:
        if not raw_path.is_dir():
            raise PipelineError(f"Raw IXI directory not found: {raw_path}")
        expected_xls = clinical_path / IXI_CLINICAL_FILENAME
        if not expected_xls.is_file():
            raise PipelineError(
                f"IXI clinical metadata file not found: {expected_xls}. "
                "Clinica requires IXI.xls in the clinical directory."
            )

    cmd = [
        "clinica",
        "convert",
        "ixi-to-bids",
        str(raw_path),
        str(bids_path),
        str(clinical_path),
    ]
    if subjects_list is not None:
        cmd.extend(["-sl", str(subjects_list)])

    if dry_run:
        display_info(f"[dry-run] Would run: {' '.join(cmd)}")
        return bids_path

    bids_path.mkdir(parents=True, exist_ok=True)
    display_info(f"Running Clinica IXI-to-BIDS conversion: {' '.join(cmd)}")
    result = subprocess.run(
        cmd,
        cwd=str(raw_path),
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        details = (result.stderr or result.stdout or "").strip()
        raise PipelineError(
            f"Clinica ixi-to-bids failed with exit code {result.returncode}"
            + (f":\n{details}" if details else "")
        )

    # Nipoppy init creates bids/README.md while Clinica writes bids/README.
    # Keeping both causes BIDS validator error MULTIPLE_README_FILES.
    nipoppy_readme = bids_path / "README.md"
    clinica_readme = bids_path / "README"
    if clinica_readme.exists() and nipoppy_readme.exists():
        nipoppy_readme.unlink()

    display_success(f"Clinica BIDS conversion completed at {bids_path}")
    return bids_path


# ---------------------------------------------------------------------------
# 5. Nipoppy manifest, curation tracking, and BIDS validation
# ---------------------------------------------------------------------------


def _strip_prefix(value: str, prefix: str) -> str:
    """Remove ``prefix`` from ``value`` if present (Python 3.8 compatible)."""
    if value.startswith(prefix):
        return value[len(prefix) :]
    return value


def write_ixi_manifest_from_bids(
    study_dir: Union[str, Path],
    dry_run: bool = False,
) -> Any:
    """Build and save ``manifest.tsv`` from the converted ``bids/`` directory.

    Reading subject and session IDs directly from ``bids/`` guarantees exact
    alignment with Nipoppy's curation tracker (``sub-IXI###`` -> ``IXI###``,
    ``ses-M000`` -> ``M000``).
    """
    require_pipeline_dependencies(require_nipoppy=True, require_clinica=False)
    from nipoppy.env import BIDS_SESSION_PREFIX, BIDS_SUBJECT_PREFIX
    from nipoppy.tabular.manifest import Manifest

    layout = get_nipoppy_layout(study_dir)
    bids_dir = Path(layout.dpath_bids)

    if dry_run:
        display_info(
            f"[dry-run] Would generate {layout.fpath_manifest} from {bids_dir}"
        )
        return None

    if not bids_dir.is_dir():
        raise PipelineError(f"BIDS directory not found: {bids_dir}")

    rows: Dict[str, List[Any]] = {
        Manifest.col_participant_id: [],
        Manifest.col_visit_id: [],
        Manifest.col_session_id: [],
        Manifest.col_datatype: [],
    }

    subject_dirs = sorted(
        entry
        for entry in bids_dir.iterdir()
        if entry.is_dir() and entry.name.startswith(BIDS_SUBJECT_PREFIX)
    )

    for sub_dir in subject_dirs:
        participant_id = _strip_prefix(sub_dir.name, BIDS_SUBJECT_PREFIX)
        session_dirs = sorted(
            entry
            for entry in sub_dir.iterdir()
            if entry.is_dir() and entry.name.startswith(BIDS_SESSION_PREFIX)
        )
        for ses_dir in session_dirs:
            session_id = _strip_prefix(ses_dir.name, BIDS_SESSION_PREFIX)
            datatypes = sorted(
                entry.name
                for entry in ses_dir.iterdir()
                if entry.is_dir() and any(child.is_file() for child in entry.iterdir())
            )
            if not datatypes:
                continue
            rows[Manifest.col_participant_id].append(participant_id)
            rows[Manifest.col_visit_id].append(session_id)
            rows[Manifest.col_session_id].append(session_id)
            rows[Manifest.col_datatype].append(datatypes)

    if not rows[Manifest.col_participant_id]:
        raise PipelineError(
            f"No BIDS subjects with imaging data found in {bids_dir}. "
            "Expected sub-IXI*/ses-M000/anat/ directories."
        )

    manifest = Manifest(rows).validate()
    manifest.save_with_backup(layout.fpath_manifest, dry_run=False)
    display_success(
        f"Wrote Nipoppy manifest with {len(manifest)} subject-session record(s) to "
        f"{layout.fpath_manifest}"
    )
    return manifest


def update_nipoppy_curation_status(
    study_dir: Union[str, Path],
    dry_run: bool = False,
) -> Any:
    """Update ``sourcedata/imaging/curation_status.tsv`` via Nipoppy."""
    require_pipeline_dependencies(require_nipoppy=True, require_clinica=False)
    from nipoppy.workflows.track_curation import TrackCurationWorkflow

    root = Path(study_dir).resolve()
    if dry_run:
        display_info(f"[dry-run] Would run Nipoppy track-curation on {root}")
        return None

    display_info("Updating Nipoppy curation status...")
    workflow = TrackCurationWorkflow(dpath_root=root, dry_run=False)
    workflow.run()
    display_success("Updated Nipoppy curation status table")
    return workflow


def get_nipoppy_status(study_dir: Union[str, Path]) -> Any:
    """Run Nipoppy's status summary workflow and return the status DataFrame."""
    require_pipeline_dependencies(require_nipoppy=True, require_clinica=False)
    from nipoppy.workflows.dataset_status import StatusWorkflow

    root = Path(study_dir).resolve()
    return StatusWorkflow(dpath_root=root).run_main()


def validate_bids_directory(bids_dir: Union[str, Path]) -> Tuple[Optional[bool], str]:
    """Run ``bids-validator-deno`` or ``bids-validator`` if available on PATH.

    Returns ``(True, output)`` when valid, ``(False, output)`` when errors are
    reported, or ``(None, message)`` when no validator executable is installed.
    """
    validator_cmd: Optional[str] = None
    for candidate in ("bids-validator-deno", "bids-validator"):
        if shutil.which(candidate) is not None:
            validator_cmd = candidate
            break

    if validator_cmd is None:
        return (
            None,
            "No BIDS validator found on PATH (bids-validator-deno or bids-validator)",
        )

    result = subprocess.run(
        [validator_cmd, str(Path(bids_dir))],
        check=False,
        capture_output=True,
        text=True,
    )
    output = ((result.stdout or "") + "\n" + (result.stderr or "")).strip()
    return result.returncode == 0, output


# ---------------------------------------------------------------------------
# 6. High-level pipeline entrypoints
# ---------------------------------------------------------------------------


def bidsify_ixi_study(
    study_dir: Union[str, Path],
    delete_archive: bool = False,
    subjects_list: Optional[Union[str, Path]] = None,
    validate_bids: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Convert downloaded IXI T1w data in a Nipoppy study to BIDS with Clinica.

    Steps:
    1. Locate ``IXI-T1.tar`` in ``layout.dpath_downloads`` and ``IXI.xls`` in
       ``layout.dpath_src_tabular``.
    2. Extract ``IXI-T1.tar`` into ``layout.dpath_scratch/ixi_raw/IXI-T1/``.
    3. Run ``clinica convert ixi-to-bids <raw_dir> <study>/bids <clinical_dir>``.
    4. Write ``manifest.tsv`` so subject and session IDs match ``bids/``.
    5. Run Nipoppy curation tracking so ``nipoppy status`` shows BIDS as done.
    6. Delete ``IXI-T1.tar`` only when ``delete_archive=True`` and steps 1-5 pass.
    7. Optionally run the BIDS validator.
    """
    require_pipeline_dependencies(require_nipoppy=True, require_clinica=True)
    root = Path(study_dir).resolve()
    layout = get_nipoppy_layout(root)

    tar_path = Path(layout.dpath_downloads) / IXI_TAR_FILENAME
    clinical_dir = Path(layout.dpath_src_tabular)
    clinical_file = clinical_dir / IXI_CLINICAL_FILENAME
    bids_dir = Path(layout.dpath_bids)
    scratch_dir = Path(layout.dpath_scratch)

    if not dry_run:
        if not tar_path.is_file():
            raise PipelineError(
                f"IXI archive not found at {tar_path}. "
                "Download IXI first (e.g. 'neurodatahub ixi <study_dir>' or "
                "'neurodatahub pull IXI <study_dir> --nipoppy')."
            )
        if not clinical_file.is_file():
            raise PipelineError(
                f"IXI clinical metadata file not found at {clinical_file}. "
                "Clinica requires IXI.xls in sourcedata/tabular/."
            )

    if dry_run:
        raw_dir = scratch_dir / IXI_RAW_SUBDIR
        display_info(
            f"[dry-run] Would extract {tar_path} into {raw_dir / IXI_MODALITY_DIR}"
        )
    else:
        raw_dir = extract_ixi_tar(tar_path=tar_path, scratch_dir=scratch_dir)

    convert_ixi_to_bids(
        raw_dir=raw_dir,
        bids_dir=bids_dir,
        clinical_dir=clinical_dir,
        subjects_list=subjects_list,
        dry_run=dry_run,
    )

    manifest = write_ixi_manifest_from_bids(root, dry_run=dry_run)
    update_nipoppy_curation_status(root, dry_run=dry_run)

    archive_deleted = False
    if delete_archive:
        if dry_run:
            display_info(f"[dry-run] Would delete archive {tar_path}")
        elif tar_path.exists():
            tar_path.unlink()
            archive_deleted = True
            display_info(f"Deleted archive {tar_path}")

    bids_valid: Optional[bool] = None
    bids_validation_output = ""
    if validate_bids and not dry_run:
        bids_valid, bids_validation_output = validate_bids_directory(bids_dir)
        if bids_valid is True:
            display_success("BIDS validation passed")
        elif bids_valid is False:
            display_warning(
                f"BIDS validation reported errors:\n{bids_validation_output}"
            )
        else:
            display_warning(bids_validation_output)

    status_df = None if dry_run else get_nipoppy_status(root)

    return {
        "study_dir": root,
        "tar_path": tar_path,
        "clinical_file": clinical_file,
        "raw_dir": raw_dir,
        "bids_dir": bids_dir,
        "manifest_path": Path(layout.fpath_manifest),
        "curation_status_path": Path(layout.fpath_curation_status),
        "manifest": manifest,
        "status": status_df,
        "archive_deleted": archive_deleted,
        "bids_valid": bids_valid,
        "bids_validation_output": bids_validation_output,
    }


def run_ixi_pipeline(
    study_dir: Union[str, Path],
    dataset: Optional[Dict[str, Any]] = None,
    delete_archive: bool = False,
    force_download: bool = False,
    skip_bidsify: bool = False,
    subjects_list: Optional[Union[str, Path]] = None,
    validate_bids: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Run the full IXI T1w pipeline: Nipoppy init, download, Clinica BIDS, and status."""
    require_pipeline_dependencies(
        require_nipoppy=True,
        require_clinica=not skip_bidsify,
    )

    root = Path(study_dir).resolve()
    layout = init_nipoppy_study(root, dry_run=dry_run)
    tar_path, clinical_file = download_ixi_inputs(
        study_dir=root,
        dataset=dataset,
        force_download=force_download,
        dry_run=dry_run,
    )

    if skip_bidsify:
        return {
            "study_dir": root,
            "tar_path": tar_path,
            "clinical_file": clinical_file,
            "bids_dir": Path(layout.dpath_bids),
            "manifest_path": Path(layout.fpath_manifest),
            "curation_status_path": Path(layout.fpath_curation_status),
            "archive_deleted": False,
            "bids_valid": None,
            "bids_validation_output": "",
        }

    return bidsify_ixi_study(
        study_dir=root,
        delete_archive=delete_archive,
        subjects_list=subjects_list,
        validate_bids=validate_bids,
        dry_run=dry_run,
    )
