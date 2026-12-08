"""Tests for the IXI Nipoppy + Clinica BIDS pipeline."""

import importlib.util
import io
import json
import shutil
import struct
import subprocess
import tarfile
import zlib
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from neurodatahub.cli import main
from neurodatahub.exceptions import DependencyError, PipelineError
from neurodatahub.ixi_pipeline import (
    IXI_CLINICAL_FILENAME,
    IXI_SESSION_ID,
    IXI_TAR_FILENAME,
    PIPELINE_INSTALL_COMMAND,
    bidsify_ixi_study,
    extract_ixi_tar,
    require_pipeline_deps,
    run_ixi_pipeline,
)

HAS_NIPOPPY = importlib.util.find_spec("nipoppy") is not None
HAS_CLINICA = shutil.which("clinica") is not None
BIDS_VALIDATOR = shutil.which("bids-validator-deno") or shutil.which("bids-validator")

FAKE_IXI_FILES = [
    "IXI002-Guys-0828-T1.nii.gz",
    "IXI012-HH-1211-T1.nii.gz",
    "IXI013-HH-1212-T1.nii.gz",
]


def _minimal_nifti_gz() -> bytes:
    """Minimal valid NIfTI-1 (.nii.gz) bytes (2x2x1 float32)."""
    hdr = bytearray(348)
    struct.pack_into("<i", hdr, 0, 348)
    struct.pack_into("<8h", hdr, 40, 3, 2, 2, 1, 1, 1, 1, 1)
    struct.pack_into("<hh", hdr, 70, 16, 32)
    struct.pack_into("<8f", hdr, 76, 1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0)
    struct.pack_into("<f", hdr, 108, 352.0)
    struct.pack_into("<b", hdr, 123, 2)  # mm
    struct.pack_into("<hh", hdr, 252, 1, 1)
    struct.pack_into("<4f", hdr, 280, 1.0, 0.0, 0.0, 0.0)
    struct.pack_into("<4f", hdr, 296, 0.0, 1.0, 0.0, 0.0)
    struct.pack_into("<4f", hdr, 312, 0.0, 0.0, 1.0, 0.0)
    hdr[344:348] = b"n+1\x00"
    raw = bytes(hdr) + b"\x00\x00\x00\x00" + struct.pack("<4f", 0.0, 0.0, 0.0, 0.0)
    comp = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
    return comp.compress(raw) + comp.flush()


def _write_fake_ixi_tar(tar_path: Path) -> Path:
    """Create a small 3-subject IXI-T1.tar matching the flat real archive."""
    nii = _minimal_nifti_gz()
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "w") as tar:
        for fname in FAKE_IXI_FILES:
            info = tarfile.TarInfo(name=fname)
            info.size = len(nii)
            tar.addfile(info, io.BytesIO(nii))
    return tar_path


def _write_fake_ixi_xls(xls_path: Path) -> Path:
    """Create a minimal Excel file with the sheets Clinica expects in IXI.xls."""
    import pandas as pd

    xls_path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(xls_path, engine="openpyxl") as writer:
        pd.DataFrame(
            {
                "IXI_ID": [2, 12, 13],
                "SEX_ID (1=m, 2=f)": [2, 1, 2],
                "HEIGHT": [165, 180, 170],
                "WEIGHT": [60, 75, 64],
                "ETHNIC_ID": [1, 1, 1],
                "MARITAL_ID": [1, 2, 1],
                "OCCUPATION_ID": [1, 1, 1],
                "QUALIFICATION_ID": [5, 5, 5],
                "DOB": ["1970-01-01", "1967-05-10", "1980-03-20"],
                "DATE_AVAILABLE": [1, 1, 1],
                "STUDY_DATE": ["2005-11-18", "2005-06-01", "2005-09-12"],
                "AGE": [35.8, 38.0, 25.5],
            }
        ).to_excel(writer, sheet_name="Sheet1", index=False)
        pd.DataFrame({"ID": [1], "ETHNIC": ["White"]}).to_excel(
            writer, sheet_name="Ethnicity", index=False
        )
        pd.DataFrame({"ID": [1, 2], "MARITAL": ["Single", "Married"]}).to_excel(
            writer, sheet_name="Marital Status", index=False
        )
        pd.DataFrame({"ID": [1], "OCCUPATION": ["Full time"]}).to_excel(
            writer, sheet_name="Occupation", index=False
        )
        pd.DataFrame({"ID": [5], "QUALIFICATION": ["Degree"]}).to_excel(
            writer, sheet_name="Qualification", index=False
        )
    return xls_path


def _fake_clinica_run(cmd, **_kwargs):
    """Fallback Clinica simulator when Clinica is not installed."""
    raw_dir, bids_dir = Path(cmd[3]), Path(cmd[4])
    bids_dir.mkdir(parents=True, exist_ok=True)
    (bids_dir / "dataset_description.json").write_text(
        json.dumps({"Name": "IXI", "BIDSVersion": "1.8.0", "DatasetType": "raw"})
    )
    (bids_dir / "README").write_text("IXI dataset converted by Clinica.\n")
    rows = ["participant_id\tsource_id"]
    for nii in sorted((raw_dir / "IXI-T1").glob("IXI*.nii.gz")):
        subj = nii.name.split("-")[0]
        bids_sub, bids_ses = f"sub-{subj}", f"ses-{IXI_SESSION_ID}"
        anat = bids_dir / bids_sub / bids_ses / "anat"
        anat.mkdir(parents=True, exist_ok=True)
        shutil.copy2(nii, anat / f"{bids_sub}_{bids_ses}_T1w.nii.gz")
        rows.append(f"{bids_sub}\t{subj}")
    (bids_dir / "participants.tsv").write_text("\n".join(rows) + "\n")
    return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")


def test_missing_pipeline_dependencies_shows_install_command():
    with patch("importlib.util.find_spec", return_value=None), patch(
        "shutil.which", return_value=None
    ):
        with pytest.raises(DependencyError) as exc_info:
            require_pipeline_deps()
    assert PIPELINE_INSTALL_COMMAND in str(exc_info.value)


def test_extract_ixi_tar_preserves_original_filenames(tmp_path):
    tar_path = _write_fake_ixi_tar(tmp_path / IXI_TAR_FILENAME)
    raw_dir = extract_ixi_tar(tar_path, tmp_path / "scratch")
    assert sorted(p.name for p in (raw_dir / "IXI-T1").glob("*.nii.gz")) == sorted(
        FAKE_IXI_FILES
    )


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_bidsify_ixi_study_end_to_end(tmp_path):
    """End-to-end test using real Nipoppy (and real Clinica + BIDS validator when installed)."""
    from nipoppy.tabular.curation_status import CurationStatusTable
    from nipoppy.tabular.manifest import Manifest
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "ixi_study"
    InitWorkflow(dpath_root=study_dir).run()

    tar_path = _write_fake_ixi_tar(
        study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
    )
    _write_fake_ixi_xls(study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME)

    if HAS_CLINICA:
        status_df = bidsify_ixi_study(study_dir, delete_archive=False)
    else:
        with patch("shutil.which", return_value="/usr/local/bin/clinica"), patch(
            "neurodatahub.ixi_pipeline.subprocess.run", side_effect=_fake_clinica_run
        ):
            status_df = bidsify_ixi_study(study_dir, delete_archive=False)

    # Archive kept by default; extracted files live under scratch/
    assert tar_path.exists()
    assert (study_dir / "scratch" / "ixi_raw" / "IXI-T1").is_dir()

    # Subject IDs in bids/ match manifest.tsv
    bids_subjects = sorted(
        p.name.replace("sub-", "", 1) for p in (study_dir / "bids").glob("sub-*")
    )
    manifest = Manifest.load(study_dir / "manifest.tsv")
    assert bids_subjects == ["IXI002", "IXI012", "IXI013"]
    assert sorted(manifest[Manifest.col_participant_id].tolist()) == bids_subjects

    # nipoppy curation status and nipoppy status report all 3 subjects in BIDS
    curation = CurationStatusTable.load(
        study_dir / "sourcedata" / "imaging" / "curation_status.tsv"
    )
    assert curation[CurationStatusTable.col_in_bids].all()
    assert int(status_df.loc[IXI_SESSION_ID, "in_bids"]) == 3

    if BIDS_VALIDATOR:
        proc = subprocess.run(
            [BIDS_VALIDATOR, str(study_dir / "bids")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_delete_archive_deletes_only_after_success(tmp_path):
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "delete_study"
    InitWorkflow(dpath_root=study_dir).run()

    tar_path = _write_fake_ixi_tar(
        study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
    )
    _write_fake_ixi_xls(study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME)

    failed = subprocess.CompletedProcess(
        args=["clinica"], returncode=1, stdout="", stderr="failed"
    )
    with patch("shutil.which", return_value="/usr/local/bin/clinica"), patch(
        "neurodatahub.ixi_pipeline.subprocess.run", return_value=failed
    ):
        with pytest.raises(PipelineError):
            bidsify_ixi_study(study_dir, delete_archive=True)
    assert tar_path.exists()

    with patch("shutil.which", return_value="/usr/local/bin/clinica"), patch(
        "neurodatahub.ixi_pipeline.subprocess.run", side_effect=_fake_clinica_run
    ):
        bidsify_ixi_study(study_dir, delete_archive=True)
    assert not tar_path.exists()


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_run_ixi_pipeline_mocks_download(tmp_path):
    study_dir = tmp_path / "full_study"

    def fake_download(root):
        _write_fake_ixi_tar(
            Path(root) / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
        )
        _write_fake_ixi_xls(
            Path(root) / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME
        )

    with patch("shutil.which", return_value="/usr/local/bin/clinica"), patch(
        "neurodatahub.ixi_pipeline.download_ixi", side_effect=fake_download
    ), patch("neurodatahub.ixi_pipeline.subprocess.run", side_effect=_fake_clinica_run):
        status_df = run_ixi_pipeline(study_dir)

    assert (study_dir / ".nipoppy").is_dir()
    assert int(status_df.loc[IXI_SESSION_ID, "in_bids"]) == 3


def test_cli_ixi_and_bidsify(tmp_path):
    runner = CliRunner()
    study_dir = tmp_path / "demo"

    with patch("neurodatahub.cli.run_ixi_pipeline") as mock_run:
        res = runner.invoke(
            main, ["ixi", str(study_dir), "--force", "--delete-archive"]
        )
    assert res.exit_code == 0
    mock_run.assert_called_once_with(study_dir=str(study_dir), delete_archive=True)

    with patch("neurodatahub.cli.bidsify_ixi_study") as mock_bidsify:
        res = runner.invoke(main, ["bidsify", "IXI", str(study_dir)])
    assert res.exit_code == 0
    mock_bidsify.assert_called_once_with(study_dir=str(study_dir), delete_archive=False)

    with patch("neurodatahub.cli.display_error") as mock_err:
        res = runner.invoke(main, ["bidsify", "HBN", str(study_dir)])
    assert res.exit_code == 1
    mock_err.assert_called_once()
