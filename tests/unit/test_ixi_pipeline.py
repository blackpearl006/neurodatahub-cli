"""Simple single-logic tests for the IXI Nipoppy + Clinica BIDS pipeline."""

import importlib.util
import io
import json
import shutil
import struct
import subprocess
import tarfile
import zlib
from pathlib import Path

import pytest
import requests
from click.testing import CliRunner

from neurodatahub.cli import main
from neurodatahub.ixi_pipeline import (
    IXI_CLINICAL_FILENAME,
    IXI_SESSION_ID,
    IXI_T1_URL,
    IXI_TAR_FILENAME,
    IXI_XLS_URL,
    PIPELINE_INSTALL_COMMAND,
    DependencyError,
    DownloadError,
    PipelineError,
    _download_with_requests,
    bidsify_ixi_study,
    download_ixi,
    extract_ixi_tar,
    require_pipeline_deps,
    run_clinica_ixi_to_bids,
    run_ixi_pipeline,
    update_nipoppy_from_bids,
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
    struct.pack_into("<b", hdr, 123, 2)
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


def test_require_pipeline_deps_succeeds_when_nipoppy_and_clinica_installed(mocker):
    mocker.patch("importlib.util.find_spec", return_value=object())
    mocker.patch("shutil.which", return_value="/usr/local/bin/clinica")

    require_pipeline_deps()


def test_require_pipeline_deps_raises_when_nipoppy_missing(mocker):
    mocker.patch("importlib.util.find_spec", return_value=None)
    mocker.patch("shutil.which", return_value="/usr/local/bin/clinica")

    with pytest.raises(DependencyError) as exc_info:
        require_pipeline_deps()

    assert exc_info.value.dependency == "nipoppy"
    assert PIPELINE_INSTALL_COMMAND in str(exc_info.value)


def test_require_pipeline_deps_raises_when_clinica_missing(mocker):
    mocker.patch("importlib.util.find_spec", return_value=object())
    mocker.patch("shutil.which", return_value=None)

    with pytest.raises(DependencyError) as exc_info:
        require_pipeline_deps()

    assert exc_info.value.dependency == "clinica"


def test_require_pipeline_deps_lists_both_when_both_missing(mocker):
    mocker.patch("importlib.util.find_spec", return_value=None)
    mocker.patch("shutil.which", return_value=None)

    with pytest.raises(DependencyError) as exc_info:
        require_pipeline_deps()

    assert exc_info.value.dependency == "nipoppy, clinica"


def test_download_with_requests_writes_chunks_and_removes_part_file(mocker, tmp_path):
    response = mocker.MagicMock()
    response.iter_content.return_value = [b"abc", b"", b"def"]
    mocker.patch("neurodatahub.ixi_pipeline.requests.get", return_value=response)
    dest = tmp_path / "nested" / "IXI.xls"

    _download_with_requests("https://example.com/IXI.xls", dest)

    assert dest.read_bytes() == b"abcdef"
    assert not (tmp_path / "nested" / "IXI.xls.part").exists()


def test_download_with_requests_raises_download_error_on_http_error(mocker, tmp_path):
    dest = tmp_path / "IXI.xls"
    part = tmp_path / "IXI.xls.part"
    part.write_bytes(b"partial")
    mocker.patch(
        "neurodatahub.ixi_pipeline.requests.get",
        side_effect=requests.exceptions.Timeout("timed out"),
    )

    with pytest.raises(DownloadError, match="Failed downloading"):
        _download_with_requests("https://example.com/IXI.xls", dest)

    assert not dest.exists()
    assert not part.exists()


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_download_ixi_uses_aria2c_when_available(mocker, tmp_path):
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "study"
    InitWorkflow(dpath_root=study_dir).run()

    mocker.patch("neurodatahub.ixi_pipeline.check_dependency", return_value=True)
    mock_run = mocker.patch(
        "neurodatahub.ixi_pipeline.subprocess.run",
        return_value=subprocess.CompletedProcess(args=["aria2c"], returncode=0),
    )
    mock_dl = mocker.patch("neurodatahub.ixi_pipeline._download_with_requests")

    download_ixi(study_dir)

    assert IXI_T1_URL in mock_run.call_args[0][0]
    mock_dl.assert_called_once_with(
        IXI_XLS_URL, study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME
    )


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_download_ixi_raises_download_error_when_aria2c_fails(mocker, tmp_path):
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "study"
    InitWorkflow(dpath_root=study_dir).run()

    mocker.patch("neurodatahub.ixi_pipeline.check_dependency", return_value=True)
    mocker.patch(
        "neurodatahub.ixi_pipeline.subprocess.run",
        return_value=subprocess.CompletedProcess(args=["aria2c"], returncode=1),
    )

    with pytest.raises(DownloadError, match="aria2c failed"):
        download_ixi(study_dir)


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_download_ixi_uses_requests_fallback_when_aria2c_unavailable(mocker, tmp_path):
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "study"
    InitWorkflow(dpath_root=study_dir).run()

    mocker.patch("neurodatahub.ixi_pipeline.check_dependency", return_value=False)
    mock_dl = mocker.patch("neurodatahub.ixi_pipeline._download_with_requests")

    download_ixi(study_dir)

    assert mock_dl.call_count == 2
    assert mock_dl.call_args_list[0][0][0] == IXI_T1_URL
    assert mock_dl.call_args_list[1][0][0] == IXI_XLS_URL


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_download_ixi_skips_downloads_when_files_already_exist(mocker, tmp_path):
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "study"
    InitWorkflow(dpath_root=study_dir).run()
    (study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME).write_text(
        "tar"
    )
    (study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME).write_text("xls")

    mock_run = mocker.patch("neurodatahub.ixi_pipeline.subprocess.run")
    mock_dl = mocker.patch("neurodatahub.ixi_pipeline._download_with_requests")

    download_ixi(study_dir)

    mock_run.assert_not_called()
    mock_dl.assert_not_called()


def test_extract_ixi_tar_preserves_original_filenames(tmp_path):
    tar_path = _write_fake_ixi_tar(tmp_path / IXI_TAR_FILENAME)

    raw_dir = extract_ixi_tar(tar_path, tmp_path / "scratch")

    assert sorted(p.name for p in (raw_dir / "IXI-T1").glob("*.nii.gz")) == sorted(
        FAKE_IXI_FILES
    )


def test_extract_ixi_tar_replaces_existing_extracted_directory(tmp_path):
    tar_path = _write_fake_ixi_tar(tmp_path / IXI_TAR_FILENAME)
    stale_dir = tmp_path / "scratch" / "ixi_raw" / "IXI-T1"
    stale_dir.mkdir(parents=True)
    (stale_dir / "stale.txt").write_text("old")

    extract_ixi_tar(tar_path, tmp_path / "scratch")

    assert not (stale_dir / "stale.txt").exists()


def test_extract_ixi_tar_raises_pipeline_error_when_archive_missing(tmp_path):
    with pytest.raises(PipelineError, match="IXI archive not found"):
        extract_ixi_tar(tmp_path / "missing.tar", tmp_path / "scratch")


def test_extract_ixi_tar_raises_pipeline_error_on_corrupted_archive(tmp_path):
    bad_tar = tmp_path / IXI_TAR_FILENAME
    bad_tar.write_text("not a real tar archive")

    with pytest.raises(PipelineError, match="Failed to extract IXI archive"):
        extract_ixi_tar(bad_tar, tmp_path / "scratch")


def test_run_clinica_ixi_to_bids_removes_duplicate_readme_md(mocker, tmp_path):
    raw_dir = tmp_path / "raw"
    bids_dir = tmp_path / "bids"
    clinical_dir = tmp_path / "clinical"
    raw_dir.mkdir()
    bids_dir.mkdir()
    clinical_dir.mkdir()
    (bids_dir / "README").write_text("clinica readme")
    (bids_dir / "README.md").write_text("nipoppy readme")
    mocker.patch(
        "neurodatahub.ixi_pipeline.subprocess.run",
        return_value=subprocess.CompletedProcess(
            args=["clinica"], returncode=0, stdout="", stderr=""
        ),
    )

    run_clinica_ixi_to_bids(raw_dir, bids_dir, clinical_dir)

    assert (bids_dir / "README").exists()
    assert not (bids_dir / "README.md").exists()


def test_run_clinica_ixi_to_bids_keeps_readme_md_when_plain_readme_absent(
    mocker, tmp_path
):
    raw_dir = tmp_path / "raw"
    bids_dir = tmp_path / "bids"
    clinical_dir = tmp_path / "clinical"
    raw_dir.mkdir()
    bids_dir.mkdir()
    clinical_dir.mkdir()
    (bids_dir / "README.md").write_text("nipoppy readme")
    mocker.patch(
        "neurodatahub.ixi_pipeline.subprocess.run",
        return_value=subprocess.CompletedProcess(
            args=["clinica"], returncode=0, stdout="", stderr=""
        ),
    )

    run_clinica_ixi_to_bids(raw_dir, bids_dir, clinical_dir)

    assert (bids_dir / "README.md").exists()


def test_run_clinica_ixi_to_bids_raises_pipeline_error_on_nonzero_exit(
    mocker, tmp_path
):
    raw_dir = tmp_path / "raw"
    bids_dir = tmp_path / "bids"
    clinical_dir = tmp_path / "clinical"
    raw_dir.mkdir()
    mocker.patch(
        "neurodatahub.ixi_pipeline.subprocess.run",
        return_value=subprocess.CompletedProcess(
            args=["clinica"], returncode=2, stdout="", stderr="clinica boom"
        ),
    )

    with pytest.raises(PipelineError, match="clinica boom"):
        run_clinica_ixi_to_bids(raw_dir, bids_dir, clinical_dir)


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_update_nipoppy_from_bids_raises_when_no_subjects_exist(tmp_path):
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "empty_study"
    InitWorkflow(dpath_root=study_dir).run()

    with pytest.raises(PipelineError, match="No BIDS subjects found"):
        update_nipoppy_from_bids(study_dir)


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_bidsify_ixi_study_raises_when_nipoppy_not_initialized(mocker, tmp_path):
    mocker.patch("neurodatahub.ixi_pipeline.require_pipeline_deps")
    uninit_dir = tmp_path / "not_a_study"
    uninit_dir.mkdir()

    with pytest.raises(PipelineError, match="Not a Nipoppy study"):
        bidsify_ixi_study(uninit_dir)


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_bidsify_ixi_study_raises_when_clinical_xls_missing(mocker, tmp_path):
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "missing_xls_study"
    InitWorkflow(dpath_root=study_dir).run()
    mocker.patch("neurodatahub.ixi_pipeline.require_pipeline_deps")

    with pytest.raises(PipelineError, match="Clinical file not found"):
        bidsify_ixi_study(study_dir)


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_bidsify_ixi_study_end_to_end_with_real_nipoppy_and_clinica(mocker, tmp_path):
    """End-to-end test using real Nipoppy (and Clinica + BIDS validator if present)."""
    from nipoppy.tabular.curation_status import CurationStatusTable
    from nipoppy.tabular.manifest import Manifest
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "ixi_study"
    InitWorkflow(dpath_root=study_dir).run()

    tar_path = _write_fake_ixi_tar(
        study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
    )
    _write_fake_ixi_xls(study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME)

    if not HAS_CLINICA:
        mocker.patch("shutil.which", return_value="/usr/local/bin/clinica")
        mocker.patch(
            "neurodatahub.ixi_pipeline.subprocess.run", side_effect=_fake_clinica_run
        )

    status_df = bidsify_ixi_study(study_dir, delete_archive=False)

    assert tar_path.exists()
    assert (study_dir / "scratch" / "ixi_raw" / "IXI-T1").is_dir()

    bids_subjects = sorted(
        p.name.replace("sub-", "", 1) for p in (study_dir / "bids").glob("sub-*")
    )
    manifest = Manifest.load(study_dir / "manifest.tsv")
    assert bids_subjects == ["IXI002", "IXI012", "IXI013"]
    assert sorted(manifest[Manifest.col_participant_id].tolist()) == bids_subjects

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
def test_bidsify_ixi_study_keeps_archive_when_clinica_fails(mocker, tmp_path):
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "keep_on_fail"
    InitWorkflow(dpath_root=study_dir).run()
    tar_path = _write_fake_ixi_tar(
        study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
    )
    _write_fake_ixi_xls(study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME)

    mocker.patch("shutil.which", return_value="/usr/local/bin/clinica")
    mocker.patch(
        "neurodatahub.ixi_pipeline.subprocess.run",
        return_value=subprocess.CompletedProcess(
            args=["clinica"], returncode=1, stdout="", stderr="failed"
        ),
    )

    with pytest.raises(PipelineError):
        bidsify_ixi_study(study_dir, delete_archive=True)

    assert tar_path.exists()


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_bidsify_ixi_study_deletes_archive_after_success_when_requested(
    mocker, tmp_path
):
    from nipoppy.workflows.dataset_init import InitWorkflow

    study_dir = tmp_path / "delete_on_success"
    InitWorkflow(dpath_root=study_dir).run()
    tar_path = _write_fake_ixi_tar(
        study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
    )
    _write_fake_ixi_xls(study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME)

    mocker.patch("shutil.which", return_value="/usr/local/bin/clinica")
    mocker.patch(
        "neurodatahub.ixi_pipeline.subprocess.run", side_effect=_fake_clinica_run
    )

    bidsify_ixi_study(study_dir, delete_archive=True)

    assert not tar_path.exists()


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_run_ixi_pipeline_initializes_new_study_and_runs_bidsify(mocker, tmp_path):
    study_dir = tmp_path / "full_study"

    def fake_download(root):
        _write_fake_ixi_tar(
            Path(root) / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
        )
        _write_fake_ixi_xls(
            Path(root) / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME
        )

    mocker.patch("shutil.which", return_value="/usr/local/bin/clinica")
    mocker.patch("neurodatahub.ixi_pipeline.download_ixi", side_effect=fake_download)
    mocker.patch(
        "neurodatahub.ixi_pipeline.subprocess.run", side_effect=_fake_clinica_run
    )

    status_df = run_ixi_pipeline(study_dir)

    assert (study_dir / ".nipoppy").is_dir()
    assert int(status_df.loc[IXI_SESSION_ID, "in_bids"]) == 3


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy extra not installed")
def test_run_ixi_pipeline_skips_init_for_existing_study(mocker, tmp_path):
    study_dir = tmp_path / "existing_study"
    (study_dir / ".nipoppy").mkdir(parents=True)

    mocker.patch("neurodatahub.ixi_pipeline.require_pipeline_deps")
    mock_init = mocker.patch("nipoppy.workflows.dataset_init.InitWorkflow")
    mocker.patch("neurodatahub.ixi_pipeline.download_ixi")
    mock_bidsify = mocker.patch(
        "neurodatahub.ixi_pipeline.bidsify_ixi_study", return_value="ok"
    )

    result = run_ixi_pipeline(study_dir, delete_archive=True)

    mock_init.assert_not_called()
    mock_bidsify.assert_called_once_with(study_dir.resolve(), delete_archive=True)
    assert result == "ok"


def test_cli_ixi_calls_pipeline_when_force_flag_given(mocker, tmp_path):
    runner = CliRunner()
    study_dir = tmp_path / "demo"
    mock_run = mocker.patch("neurodatahub.cli.run_ixi_pipeline")

    res = runner.invoke(main, ["ixi", str(study_dir), "--force", "--delete-archive"])

    assert res.exit_code == 0
    mock_run.assert_called_once_with(study_dir=str(study_dir), delete_archive=True)


def test_cli_ixi_cancels_when_user_declines_confirmation(mocker, tmp_path):
    runner = CliRunner()
    study_dir = tmp_path / "demo"
    mocker.patch("neurodatahub.cli.get_confirmation", return_value=False)
    mock_run = mocker.patch("neurodatahub.cli.run_ixi_pipeline")
    mock_info = mocker.patch("neurodatahub.cli.display_info")

    res = runner.invoke(main, ["ixi", str(study_dir)])

    assert res.exit_code == 0
    mock_run.assert_not_called()
    mock_info.assert_called_once_with("Pipeline cancelled")


def test_cli_ixi_exits_nonzero_on_pipeline_error(mocker, tmp_path):
    runner = CliRunner()
    study_dir = tmp_path / "demo"
    mocker.patch(
        "neurodatahub.cli.run_ixi_pipeline", side_effect=PipelineError("bad pipeline")
    )
    mock_err = mocker.patch("neurodatahub.cli.display_error")

    res = runner.invoke(main, ["ixi", str(study_dir), "--force"])

    assert res.exit_code == 1
    mock_err.assert_called_once_with("bad pipeline")


def test_cli_bidsify_runs_for_ixi_case_insensitively(mocker, tmp_path):
    runner = CliRunner()
    study_dir = tmp_path / "demo"
    mock_bidsify = mocker.patch("neurodatahub.cli.bidsify_ixi_study")

    res = runner.invoke(main, ["bidsify", "ixi", str(study_dir), "--delete-archive"])

    assert res.exit_code == 0
    mock_bidsify.assert_called_once_with(study_dir=str(study_dir), delete_archive=True)


def test_cli_bidsify_rejects_unsupported_dataset(mocker, tmp_path):
    runner = CliRunner()
    study_dir = tmp_path / "demo"
    mock_err = mocker.patch("neurodatahub.cli.display_error")

    res = runner.invoke(main, ["bidsify", "HBN", str(study_dir)])

    assert res.exit_code == 1
    mock_err.assert_called_once()


def test_cli_bidsify_exits_nonzero_on_dependency_error(mocker, tmp_path):
    runner = CliRunner()
    study_dir = tmp_path / "demo"
    mocker.patch(
        "neurodatahub.cli.bidsify_ixi_study",
        side_effect=DependencyError("clinica"),
    )
    mock_err = mocker.patch("neurodatahub.cli.display_error")

    res = runner.invoke(main, ["bidsify", "IXI", str(study_dir)])

    assert res.exit_code == 1
    mock_err.assert_called_once()
