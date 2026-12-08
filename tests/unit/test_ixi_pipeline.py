"""Comprehensive unit and end-to-end tests for the IXI Nipoppy + Clinica pipeline."""

import io
import json
import shutil
import struct
import subprocess
import tarfile
import zlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from neurodatahub.cli import main
from neurodatahub.exceptions import DependencyError, DownloadError, PipelineError
from neurodatahub.ixi_pipeline import (
    IXI_CLINICAL_FILENAME,
    IXI_SESSION_ID,
    IXI_TAR_FILENAME,
    PIPELINE_INSTALL_COMMAND,
    _download_file_requests,
    bidsify_ixi_study,
    check_pipeline_dependencies,
    convert_ixi_to_bids,
    download_ixi_inputs,
    extract_ixi_tar,
    get_ixi_urls,
    require_pipeline_dependencies,
    run_ixi_pipeline,
    validate_bids_directory,
)

HAS_NIPOPPY = (
    check_pipeline_dependencies(require_nipoppy=True, require_clinica=False) == []
)
HAS_CLINICA = (
    check_pipeline_dependencies(require_nipoppy=False, require_clinica=True) == []
)
HAS_BIDS_VALIDATOR = (
    shutil.which("bids-validator-deno") is not None
    or shutil.which("bids-validator") is not None
)

FAKE_IXI_FILES = [
    ("IXI002", "Guys", "0828", "IXI002-Guys-0828-T1.nii.gz"),
    ("IXI012", "HH", "1211", "IXI012-HH-1211-T1.nii.gz"),
    ("IXI013", "HH", "1212", "IXI013-HH-1212-T1.nii.gz"),
]


def _make_minimal_nifti_gz_bytes() -> bytes:
    """Create minimal valid NIfTI-1 (.nii.gz) bytes without requiring nibabel."""
    header = bytearray(348)
    struct.pack_into("<i", header, 0, 348)  # sizeof_hdr
    struct.pack_into("<8h", header, 40, 3, 2, 2, 1, 1, 1, 1, 1)  # dim
    struct.pack_into("<h", header, 70, 16)  # datatype = NIFTI_TYPE_FLOAT32
    struct.pack_into("<h", header, 72, 32)  # bitpix = 32
    struct.pack_into("<8f", header, 76, 1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0)
    struct.pack_into("<f", header, 108, 352.0)  # vox_offset
    struct.pack_into("<b", header, 123, 2)  # xyzt_units = mm
    struct.pack_into("<h", header, 252, 1)  # qform_code
    struct.pack_into("<h", header, 254, 1)  # sform_code
    struct.pack_into("<4f", header, 280, 1.0, 0.0, 0.0, 0.0)  # srow_x
    struct.pack_into("<4f", header, 296, 0.0, 1.0, 0.0, 0.0)  # srow_y
    struct.pack_into("<4f", header, 312, 0.0, 0.0, 1.0, 0.0)  # srow_z
    header[344:348] = b"n+1\x00"

    extender = b"\x00\x00\x00\x00"
    voxels = struct.pack("<4f", 0.0, 0.0, 0.0, 0.0)
    raw = bytes(header) + extender + voxels

    compressor = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
    return compressor.compress(raw) + compressor.flush()


def _create_fake_ixi_tar(tar_path: Path, nested: bool = False) -> Path:
    """Create a small fake IXI-T1.tar archive with 3 fake NIfTI subjects."""
    nii_bytes = _make_minimal_nifti_gz_bytes()
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "w") as tar:
        for _, _, _, fname in FAKE_IXI_FILES:
            arcname = f"IXI-T1/{fname}" if nested else fname
            info = tarfile.TarInfo(name=arcname)
            info.size = len(nii_bytes)
            tar.addfile(info, io.BytesIO(nii_bytes))
    return tar_path


def _create_offline_ixi_xls(xls_path: Path) -> Path:
    """Create a minimal Excel workbook matching the sheets Clinica expects in IXI.xls."""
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


def _fake_clinica_ixi_to_bids(cmd, **_kwargs):
    """Simulate ``clinica convert ixi-to-bids <raw_dir> <bids_dir> <clinical_dir>``."""
    assert cmd[:3] == ["clinica", "convert", "ixi-to-bids"]
    raw_dir = Path(cmd[3])
    bids_dir = Path(cmd[4])
    clinical_dir = Path(cmd[5])

    selected_subjects = None
    if "-sl" in cmd:
        sl_path = Path(cmd[cmd.index("-sl") + 1])
        selected_subjects = {
            line.strip() for line in sl_path.read_text().splitlines() if line.strip()
        }

    assert (raw_dir / "IXI-T1").is_dir()
    assert (clinical_dir / IXI_CLINICAL_FILENAME).is_file()

    bids_dir.mkdir(parents=True, exist_ok=True)
    (bids_dir / "dataset_description.json").write_text(
        json.dumps(
            {
                "Name": "IXI",
                "BIDSVersion": "1.8.0",
                "DatasetType": "raw",
            },
            indent=2,
        )
    )
    (bids_dir / "README").write_text(
        "IXI is the Information eXtraction from Images dataset.\n"
        "Converted to BIDS with Clinica.\n"
    )
    (bids_dir / ".bidsignore").write_text("swi/\nconversion_info/\n")

    participant_lines = ["participant_id\tsource_id\tsex\tage"]
    for nii_file in sorted((raw_dir / "IXI-T1").glob("IXI*.nii.gz")):
        parts = nii_file.name.split(".")[0].split("-")
        subj_id, hospital = parts[0], parts[1]
        if selected_subjects is not None and subj_id not in selected_subjects:
            continue

        bids_sub = f"sub-{subj_id}"
        bids_ses = f"ses-{IXI_SESSION_ID}"

        sub_dir = bids_dir / bids_sub
        ses_dir = sub_dir / bids_ses
        anat_dir = ses_dir / "anat"
        anat_dir.mkdir(parents=True, exist_ok=True)

        target_nii = anat_dir / f"{bids_sub}_{bids_ses}_T1w.nii.gz"
        shutil.copy2(nii_file, target_nii)
        field = "3" if hospital == "HH" else "1.5"
        (anat_dir / f"{bids_sub}_{bids_ses}_T1w.json").write_text(
            json.dumps(
                {
                    "InstitutionName": hospital,
                    "MagneticFieldStrength (T)": field,
                },
                indent=2,
            )
        )
        (sub_dir / f"{bids_sub}_sessions.tsv").write_text(
            f"session_id\tsource_id\tacq_time\n{bids_ses}\t{subj_id}\t2005-11-18T00:00:00\n"
        )
        (ses_dir / f"{bids_sub}_{bids_ses}_scans.tsv").write_text(
            f"filename\nanat/{target_nii.name}\n"
        )
        participant_lines.append(f"{bids_sub}\t{subj_id}\tfemale\t35.0")

    (bids_dir / "participants.tsv").write_text("\n".join(participant_lines) + "\n")

    return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="Done", stderr="")


class TestPipelineDependencies:
    """Tests for optional [pipeline] extra dependency checks and URL handling."""

    def test_missing_nipoppy_and_clinica_message(self):
        with patch("importlib.util.find_spec", return_value=None), patch(
            "shutil.which", return_value=None
        ):
            assert check_pipeline_dependencies() == ["nipoppy", "clinica"]

            with pytest.raises(DependencyError) as exc_info:
                require_pipeline_dependencies()

            message = str(exc_info.value)
            assert "nipoppy" in message
            assert "clinica" in message
            assert PIPELINE_INSTALL_COMMAND in message

    def test_missing_clinica_only(self):
        with patch("importlib.util.find_spec", return_value=object()), patch(
            "shutil.which", return_value=None
        ):
            assert check_pipeline_dependencies() == ["clinica"]
            assert check_pipeline_dependencies(require_clinica=False) == []

    def test_get_ixi_urls_upgrades_http_to_https(self):
        dataset = {
            "base_command": (
                "aria2c -x 10 "
                "http://biomedic.doc.ic.ac.uk/brain-development/downloads/IXI/IXI-T1.tar"
            ),
            "metadata_urls": [
                "http://biomedic.doc.ic.ac.uk/brain-development/downloads/IXI/IXI.xls"
            ],
        }
        tar_url, clinical_url = get_ixi_urls(dataset)
        assert tar_url.startswith("https://")
        assert tar_url.endswith("IXI-T1.tar")
        assert clinical_url.startswith("https://")
        assert clinical_url.endswith("IXI.xls")

    def test_get_ixi_urls_defaults_when_dataset_none(self):
        tar_url, clinical_url = get_ixi_urls(None)
        assert tar_url.startswith("https://") and tar_url.endswith("IXI-T1.tar")
        assert clinical_url.startswith("https://") and clinical_url.endswith("IXI.xls")


class TestExtractIxiTar:
    """Tests for safely extracting IXI-T1.tar into scratch/ixi_raw/IXI-T1/."""

    def test_extracts_flat_tar_preserving_filenames(self, tmp_path):
        tar_path = _create_fake_ixi_tar(tmp_path / IXI_TAR_FILENAME, nested=False)
        scratch_dir = tmp_path / "scratch"

        raw_dir = extract_ixi_tar(tar_path, scratch_dir)

        assert raw_dir == scratch_dir / "ixi_raw"
        extracted = sorted(p.name for p in (raw_dir / "IXI-T1").glob("*.nii.gz"))
        assert extracted == [f[3] for f in FAKE_IXI_FILES]

    def test_extracts_nested_tar_without_double_nesting(self, tmp_path):
        tar_path = _create_fake_ixi_tar(tmp_path / IXI_TAR_FILENAME, nested=True)
        scratch_dir = tmp_path / "scratch"

        raw_dir = extract_ixi_tar(tar_path, scratch_dir)

        assert not (raw_dir / "IXI-T1" / "IXI-T1").exists()
        extracted = sorted(p.name for p in (raw_dir / "IXI-T1").glob("*.nii.gz"))
        assert extracted == [f[3] for f in FAKE_IXI_FILES]

    def test_skips_macos_appledouble_artifacts_and_cleans_stale_files(self, tmp_path):
        tar_path = tmp_path / IXI_TAR_FILENAME
        nii_bytes = _make_minimal_nifti_gz_bytes()
        with tarfile.open(tar_path, "w") as tar:
            for name, payload in (
                ("__MACOSX/._IXI002-Guys-0828-T1.nii.gz", b"junk"),
                ("._IXI002-Guys-0828-T1.nii.gz", b"junk"),
                ("IXI002-Guys-0828-T1.nii.gz", nii_bytes),
            ):
                info = tarfile.TarInfo(name=name)
                info.size = len(payload)
                tar.addfile(info, io.BytesIO(payload))

        scratch_dir = tmp_path / "scratch"
        stale = scratch_dir / "ixi_raw" / "IXI-T1" / "IXI999-HH-0001-T1.nii.gz"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"stale")

        raw_dir = extract_ixi_tar(tar_path, scratch_dir)
        files = sorted(p.name for p in (raw_dir / "IXI-T1").iterdir())
        assert files == ["IXI002-Guys-0828-T1.nii.gz"]

    @pytest.mark.parametrize("bad_name", ["../escape.nii.gz", "/etc/passwd"])
    def test_rejects_unsafe_archive_paths(self, tmp_path, bad_name):
        tar_path = tmp_path / "evil.tar"
        with tarfile.open(tar_path, "w") as tar:
            data = b"evil"
            info = tarfile.TarInfo(name=bad_name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        with pytest.raises(PipelineError, match="Unsafe path"):
            extract_ixi_tar(tar_path, tmp_path / "scratch")

    def test_raises_on_empty_archive(self, tmp_path):
        tar_path = tmp_path / "empty.tar"
        with tarfile.open(tar_path, "w"):
            pass

        with pytest.raises(PipelineError, match="No files were extracted"):
            extract_ixi_tar(tar_path, tmp_path / "scratch")

    def test_raises_on_missing_archive(self, tmp_path):
        with pytest.raises(PipelineError, match="not found"):
            extract_ixi_tar(tmp_path / "missing.tar", tmp_path / "scratch")


class TestDownloadHelpers:
    """Tests for requests streaming download and error cleanup."""

    def test_download_file_requests_writes_atomically(self, tmp_path):
        dest = tmp_path / "downloads" / "IXI.xls"
        fake_response = MagicMock()
        fake_response.headers = {"content-length": "10"}
        fake_response.iter_content.return_value = [b"hello", b"world"]

        with patch(
            "neurodatahub.ixi_pipeline.requests.get", return_value=fake_response
        ):
            result = _download_file_requests(
                "https://example.com/IXI.xls", dest, "IXI.xls"
            )

        assert result == dest
        assert dest.read_bytes() == b"helloworld"
        assert not dest.with_suffix(".xls.part").exists()

    def test_download_file_requests_cleans_part_file_on_error(self, tmp_path):
        dest = tmp_path / "downloads" / "IXI.xls"

        def failing_chunks(chunk_size=0):
            yield b"partial"
            raise RuntimeError("connection reset")

        fake_response = MagicMock()
        fake_response.headers = {"content-length": "100"}
        fake_response.iter_content.side_effect = failing_chunks

        with patch(
            "neurodatahub.ixi_pipeline.requests.get", return_value=fake_response
        ):
            with pytest.raises(DownloadError, match="connection reset"):
                _download_file_requests("https://example.com/IXI.xls", dest, "IXI.xls")

        assert not dest.exists()
        assert not dest.with_suffix(".xls.part").exists()


class TestConvertIxiToBids:
    """Tests for direct Clinica invocation and README conflict handling."""

    def test_convert_removes_nipoppy_readme_md_conflict(self, tmp_path):
        raw_dir = tmp_path / "raw"
        (raw_dir / "IXI-T1").mkdir(parents=True)
        (raw_dir / "IXI-T1" / "IXI002-Guys-0828-T1.nii.gz").write_bytes(
            _make_minimal_nifti_gz_bytes()
        )
        clinical_dir = tmp_path / "tabular"
        clinical_dir.mkdir()
        (clinical_dir / IXI_CLINICAL_FILENAME).write_bytes(b"fake xls")

        bids_dir = tmp_path / "bids"
        bids_dir.mkdir()
        (bids_dir / "README.md").write_text("Nipoppy placeholder\n")

        with patch("shutil.which", return_value="/usr/local/bin/clinica"), patch(
            "subprocess.run", side_effect=_fake_clinica_ixi_to_bids
        ):
            convert_ixi_to_bids(raw_dir, bids_dir, clinical_dir)

        assert (bids_dir / "README").exists()
        assert not (bids_dir / "README.md").exists()

    def test_convert_passes_subjects_list_flag(self, tmp_path):
        raw_dir = tmp_path / "raw"
        (raw_dir / "IXI-T1").mkdir(parents=True)
        (raw_dir / "IXI-T1" / "IXI002-Guys-0828-T1.nii.gz").write_bytes(
            _make_minimal_nifti_gz_bytes()
        )
        clinical_dir = tmp_path / "tabular"
        clinical_dir.mkdir()
        (clinical_dir / IXI_CLINICAL_FILENAME).write_bytes(b"fake xls")
        subjects_file = tmp_path / "subjects.txt"
        subjects_file.write_text("IXI002\n")
        bids_dir = tmp_path / "bids"

        captured_cmd = []

        def capture_run(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return _fake_clinica_ixi_to_bids(cmd, **kwargs)

        with patch("shutil.which", return_value="/usr/local/bin/clinica"), patch(
            "subprocess.run", side_effect=capture_run
        ):
            convert_ixi_to_bids(
                raw_dir, bids_dir, clinical_dir, subjects_list=subjects_file
            )

        assert "-sl" in captured_cmd
        assert str(subjects_file) in captured_cmd

    def test_convert_raises_on_clinica_failure(self, tmp_path):
        raw_dir = tmp_path / "raw"
        (raw_dir / "IXI-T1").mkdir(parents=True)
        clinical_dir = tmp_path / "tabular"
        clinical_dir.mkdir()
        (clinical_dir / IXI_CLINICAL_FILENAME).write_bytes(b"fake xls")

        failed = subprocess.CompletedProcess(
            args=["clinica"], returncode=1, stdout="", stderr="Clinica boom"
        )
        with patch("shutil.which", return_value="/usr/local/bin/clinica"), patch(
            "subprocess.run", return_value=failed
        ):
            with pytest.raises(PipelineError, match="Clinica boom"):
                convert_ixi_to_bids(raw_dir, tmp_path / "bids", clinical_dir)

    def test_convert_raises_when_ixi_xls_missing(self, tmp_path):
        raw_dir = tmp_path / "raw"
        raw_dir.mkdir()
        clinical_dir = tmp_path / "tabular"
        clinical_dir.mkdir()

        with patch("shutil.which", return_value="/usr/local/bin/clinica"):
            with pytest.raises(PipelineError, match="IXI.xls"):
                convert_ixi_to_bids(raw_dir, tmp_path / "bids", clinical_dir)


@pytest.mark.skipif(not HAS_NIPOPPY, reason="nipoppy optional extra not installed")
class TestIxiNipoppyEndToEnd:
    """End-to-end tests using real Nipoppy workflows and a 3-subject fake IXI tree."""

    def test_bidsify_ixi_study_end_to_end_and_bids_validation(self, tmp_path):
        from nipoppy.tabular.curation_status import CurationStatusTable
        from nipoppy.tabular.manifest import Manifest
        from nipoppy.workflows.dataset_init import InitWorkflow

        study_dir = tmp_path / "ixi_study"
        InitWorkflow(dpath_root=study_dir).run()

        tar_path = _create_fake_ixi_tar(
            study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
        )
        (study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME).write_bytes(
            b"fake xls content"
        )

        real_which = shutil.which
        real_run = subprocess.run

        with patch(
            "neurodatahub.ixi_pipeline.shutil.which",
            side_effect=lambda name: (
                "/usr/local/bin/clinica" if name == "clinica" else real_which(name)
            ),
        ), patch(
            "neurodatahub.ixi_pipeline.subprocess.run",
            side_effect=lambda cmd, **kw: (
                _fake_clinica_ixi_to_bids(cmd, **kw)
                if cmd[0] == "clinica"
                else real_run(cmd, **kw)
            ),
        ):
            result = bidsify_ixi_study(
                study_dir=study_dir,
                delete_archive=False,
                validate_bids=HAS_BIDS_VALIDATOR,
            )

        assert tar_path.exists()
        assert result["archive_deleted"] is False
        assert (study_dir / "scratch" / "ixi_raw" / "IXI-T1").is_dir()
        assert not (
            study_dir / "sourcedata" / "imaging" / "pre_reorg" / "IXI-T1"
        ).exists()

        bids_subjects = sorted(
            p.name.replace("sub-", "", 1)
            for p in (study_dir / "bids").iterdir()
            if p.is_dir() and p.name.startswith("sub-")
        )
        manifest = Manifest.load(study_dir / "manifest.tsv")
        manifest_subjects = sorted(manifest[Manifest.col_participant_id].tolist())
        assert bids_subjects == ["IXI002", "IXI012", "IXI013"]
        assert manifest_subjects == bids_subjects
        assert manifest[Manifest.col_session_id].unique().tolist() == [IXI_SESSION_ID]

        curation = CurationStatusTable.load(
            study_dir / "sourcedata" / "imaging" / "curation_status.tsv"
        )
        assert len(curation) == 3
        assert curation[CurationStatusTable.col_in_bids].all()

        status_df = result["status"]
        assert status_df is not None
        assert int(status_df.loc[IXI_SESSION_ID, CurationStatusTable.col_in_bids]) == 3
        assert int(status_df.loc[IXI_SESSION_ID, "in_manifest"]) == 3

        if shutil.which("nipoppy") is not None:
            cli_proc = subprocess.run(
                ["nipoppy", "status", "--study", str(study_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert cli_proc.returncode == 0, cli_proc.stderr

        if HAS_BIDS_VALIDATOR:
            assert result["bids_valid"] is True, result["bids_validation_output"]
            is_valid, output = validate_bids_directory(study_dir / "bids")
            assert is_valid is True, output

    def test_delete_archive_option_deletes_only_after_success(self, tmp_path):
        from nipoppy.workflows.dataset_init import InitWorkflow

        study_dir = tmp_path / "ixi_delete_study"
        InitWorkflow(dpath_root=study_dir).run()

        tar_path = _create_fake_ixi_tar(
            study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
        )
        (study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME).write_bytes(
            b"fake xls content"
        )

        failed = subprocess.CompletedProcess(
            args=["clinica"], returncode=2, stdout="", stderr="conversion error"
        )
        with patch(
            "neurodatahub.ixi_pipeline.shutil.which",
            return_value="/usr/local/bin/clinica",
        ), patch("neurodatahub.ixi_pipeline.subprocess.run", return_value=failed):
            with pytest.raises(PipelineError):
                bidsify_ixi_study(study_dir=study_dir, delete_archive=True)
        assert tar_path.exists()

        with patch(
            "neurodatahub.ixi_pipeline.shutil.which",
            return_value="/usr/local/bin/clinica",
        ), patch(
            "neurodatahub.ixi_pipeline.subprocess.run",
            side_effect=_fake_clinica_ixi_to_bids,
        ):
            result = bidsify_ixi_study(study_dir=study_dir, delete_archive=True)
        assert result["archive_deleted"] is True
        assert not tar_path.exists()

    def test_bidsify_raises_when_required_inputs_missing(self, tmp_path):
        from nipoppy.workflows.dataset_init import InitWorkflow

        study_dir = tmp_path / "missing_inputs_study"
        InitWorkflow(dpath_root=study_dir).run()

        with patch(
            "neurodatahub.ixi_pipeline.shutil.which",
            return_value="/usr/local/bin/clinica",
        ):
            with pytest.raises(PipelineError, match=IXI_TAR_FILENAME):
                bidsify_ixi_study(study_dir=study_dir)

            _create_fake_ixi_tar(
                study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
            )
            with pytest.raises(PipelineError, match=IXI_CLINICAL_FILENAME):
                bidsify_ixi_study(study_dir=study_dir)

    def test_run_ixi_pipeline_is_idempotent_on_rerun(self, tmp_path):
        study_dir = tmp_path / "full_ixi_study"

        def fake_download(study_dir, dataset=None, force_download=False, dry_run=False):
            root = Path(study_dir)
            tar_p = _create_fake_ixi_tar(
                root / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
            )
            xls_p = root / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME
            xls_p.parent.mkdir(parents=True, exist_ok=True)
            xls_p.write_bytes(b"fake xls")
            return tar_p, xls_p

        with patch(
            "neurodatahub.ixi_pipeline.shutil.which",
            return_value="/usr/local/bin/clinica",
        ), patch(
            "neurodatahub.ixi_pipeline.download_ixi_inputs", side_effect=fake_download
        ), patch(
            "neurodatahub.ixi_pipeline.subprocess.run",
            side_effect=_fake_clinica_ixi_to_bids,
        ):
            first = run_ixi_pipeline(study_dir=study_dir)
            second = run_ixi_pipeline(study_dir=study_dir)

        assert (study_dir / ".nipoppy").is_dir()
        assert (study_dir / "manifest.tsv").is_file()
        assert int(first["status"].loc[IXI_SESSION_ID, "in_bids"]) == 3
        assert int(second["status"].loc[IXI_SESSION_ID, "in_bids"]) == 3

    def test_run_ixi_pipeline_skip_bidsify_and_dry_run(self, tmp_path):
        dry_study = tmp_path / "dry_study"
        with patch(
            "neurodatahub.ixi_pipeline.shutil.which",
            return_value="/usr/local/bin/clinica",
        ):
            dry_result = run_ixi_pipeline(
                study_dir=dry_study, delete_archive=True, dry_run=True
            )
        assert not dry_study.exists()
        assert dry_result["archive_deleted"] is False

        dl_only_study = tmp_path / "dl_only_study"

        def fake_download(study_dir, dataset=None, force_download=False, dry_run=False):
            root = Path(study_dir)
            tar_p = root / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
            xls_p = root / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME
            tar_p.write_bytes(b"tar")
            xls_p.write_bytes(b"xls")
            return tar_p, xls_p

        with patch(
            "neurodatahub.ixi_pipeline.download_ixi_inputs", side_effect=fake_download
        ), patch("neurodatahub.ixi_pipeline.bidsify_ixi_study") as mock_bidsify:
            res = run_ixi_pipeline(study_dir=dl_only_study, skip_bidsify=True)

        mock_bidsify.assert_not_called()
        assert (dl_only_study / ".nipoppy").is_dir()
        assert res["tar_path"].is_file()

    def test_download_ixi_inputs_aria2c_fallback_and_force_download(self, tmp_path):
        from nipoppy.workflows.dataset_init import InitWorkflow

        study_dir = tmp_path / "dl_study"
        InitWorkflow(dpath_root=study_dir).run()

        requests_calls = []

        def fake_requests_dl(url, dest, label=""):
            requests_calls.append(url)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"content")
            return dest

        # When aria2c is missing, both IXI-T1.tar and IXI.xls fall back to requests
        with patch(
            "neurodatahub.ixi_pipeline.check_dependency", return_value=False
        ), patch(
            "neurodatahub.ixi_pipeline._download_file_requests",
            side_effect=fake_requests_dl,
        ):
            tar_p, xls_p = download_ixi_inputs(study_dir)
            assert tar_p.is_file() and xls_p.is_file()
            assert len(requests_calls) == 2
            assert all(url.startswith("https://") for url in requests_calls)

            # Second call reuses existing files
            download_ixi_inputs(study_dir)
            assert len(requests_calls) == 2

            # force_download re-fetches both files
            download_ixi_inputs(study_dir, force_download=True)
            assert len(requests_calls) == 4


@pytest.mark.skipif(
    not (HAS_NIPOPPY and HAS_CLINICA),
    reason="requires both nipoppy and clinica optional extras",
)
class TestRealClinicaEndToEnd:
    """Zero-mock offline integration tests executing real Clinica, Nipoppy, and BIDS validator."""

    def test_real_clinica_converts_fake_ixi_and_passes_bids_validator(self, tmp_path):
        from nipoppy.tabular.curation_status import CurationStatusTable
        from nipoppy.tabular.manifest import Manifest
        from nipoppy.workflows.dataset_init import InitWorkflow

        study_dir = tmp_path / "real_clinica_study"
        InitWorkflow(dpath_root=study_dir).run()

        _create_fake_ixi_tar(
            study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
        )
        _create_offline_ixi_xls(
            study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME
        )

        result = bidsify_ixi_study(
            study_dir=study_dir,
            delete_archive=False,
            validate_bids=HAS_BIDS_VALIDATOR,
        )

        # Real Clinica created all 3 subjects and removed Nipoppy's README.md conflict
        assert (study_dir / "bids" / "README").is_file()
        assert not (study_dir / "bids" / "README.md").exists()
        assert (study_dir / "bids" / "participants.tsv").is_file()

        manifest = Manifest.load(study_dir / "manifest.tsv")
        assert sorted(manifest[Manifest.col_participant_id].tolist()) == [
            "IXI002",
            "IXI012",
            "IXI013",
        ]
        assert manifest[Manifest.col_session_id].unique().tolist() == [IXI_SESSION_ID]

        curation = CurationStatusTable.load(
            study_dir / "sourcedata" / "imaging" / "curation_status.tsv"
        )
        assert curation[CurationStatusTable.col_in_bids].all()
        assert int(result["status"].loc[IXI_SESSION_ID, "in_bids"]) == 3

        if HAS_BIDS_VALIDATOR:
            assert result["bids_valid"] is True, result["bids_validation_output"]

    def test_real_clinica_respects_subjects_list_filter(self, tmp_path):
        from nipoppy.tabular.manifest import Manifest
        from nipoppy.workflows.dataset_init import InitWorkflow

        study_dir = tmp_path / "subset_clinica_study"
        InitWorkflow(dpath_root=study_dir).run()

        _create_fake_ixi_tar(
            study_dir / "sourcedata" / "imaging" / "downloads" / IXI_TAR_FILENAME
        )
        _create_offline_ixi_xls(
            study_dir / "sourcedata" / "tabular" / IXI_CLINICAL_FILENAME
        )
        subjects_file = tmp_path / "subset.txt"
        subjects_file.write_text("IXI002\nIXI013\n")

        result = bidsify_ixi_study(
            study_dir=study_dir,
            subjects_list=subjects_file,
            validate_bids=HAS_BIDS_VALIDATOR,
        )

        manifest = Manifest.load(study_dir / "manifest.tsv")
        assert sorted(manifest[Manifest.col_participant_id].tolist()) == [
            "IXI002",
            "IXI013",
        ]
        assert not (study_dir / "bids" / "sub-IXI012").exists()
        assert int(result["status"].loc[IXI_SESSION_ID, "in_bids"]) == 2
        if HAS_BIDS_VALIDATOR:
            assert result["bids_valid"] is True, result["bids_validation_output"]


class TestIxiCliCommands:
    """CLI tests for neurodatahub ixi, bidsify, and pull --nipoppy."""

    def test_ixi_command_missing_extra_exits_nonzero(self, tmp_path):
        runner = CliRunner()
        with patch(
            "neurodatahub.ixi_pipeline.check_pipeline_dependencies",
            return_value=["nipoppy", "clinica"],
        ), patch("neurodatahub.cli.display_error") as mock_error:
            result = runner.invoke(main, ["ixi", str(tmp_path / "study"), "--force"])

        assert result.exit_code == 1
        mock_error.assert_called_once()
        assert PIPELINE_INSTALL_COMMAND in mock_error.call_args[0][0]

    def test_bidsify_command_missing_extra_exits_nonzero(self, tmp_path):
        runner = CliRunner()
        with patch(
            "neurodatahub.ixi_pipeline.check_pipeline_dependencies",
            return_value=["clinica"],
        ), patch("neurodatahub.cli.display_error") as mock_error:
            result = runner.invoke(main, ["bidsify", "IXI", str(tmp_path / "study")])

        assert result.exit_code == 1
        mock_error.assert_called_once()
        assert PIPELINE_INSTALL_COMMAND in mock_error.call_args[0][0]

    def test_bidsify_command_rejects_unsupported_dataset(self, tmp_path):
        runner = CliRunner()
        with patch("neurodatahub.cli.display_error") as mock_error:
            result = runner.invoke(main, ["bidsify", "HBN", str(tmp_path / "study")])

        assert result.exit_code == 1
        mock_error.assert_called_once()
        assert "IXI" in mock_error.call_args[0][0]

    def test_pull_nipoppy_rejects_unsupported_dataset(self, tmp_path):
        runner = CliRunner()
        mock_ds = MagicMock()
        mock_ds.get_dataset.return_value = {"name": "Healthy Brain Network"}
        with patch("neurodatahub.cli.dataset_manager", mock_ds), patch(
            "neurodatahub.cli.display_error"
        ) as mock_error:
            result = runner.invoke(
                main, ["pull", "HBN", str(tmp_path / "study"), "--nipoppy", "--force"]
            )

        assert result.exit_code == 1
        mock_error.assert_called_once()
        assert "IXI" in mock_error.call_args[0][0]

    def test_ixi_command_cancelled_at_confirmation(self, tmp_path):
        runner = CliRunner()
        with patch("neurodatahub.cli.get_confirmation", return_value=False), patch(
            "neurodatahub.cli.run_ixi_pipeline"
        ) as mock_run:
            result = runner.invoke(main, ["ixi", str(tmp_path / "study")])

        assert result.exit_code == 0
        mock_run.assert_not_called()

    def test_ixi_command_invokes_pipeline(self, tmp_path):
        runner = CliRunner()
        study_dir = tmp_path / "demo_study"
        with patch("neurodatahub.cli.run_ixi_pipeline") as mock_run:
            mock_run.return_value = {"study_dir": study_dir}
            result = runner.invoke(
                main,
                [
                    "ixi",
                    str(study_dir),
                    "--force",
                    "--delete-archive",
                    "--validate-bids",
                ],
            )

        assert result.exit_code == 0, result.output
        mock_run.assert_called_once()
        kwargs = mock_run.call_args.kwargs
        assert kwargs["study_dir"] == str(study_dir)
        assert kwargs["delete_archive"] is True
        assert kwargs["validate_bids"] is True

    def test_pull_nipoppy_invokes_ixi_pipeline(self, tmp_path):
        runner = CliRunner()
        study_dir = tmp_path / "pull_study"
        with patch("neurodatahub.cli.run_ixi_pipeline") as mock_run:
            mock_run.return_value = {"study_dir": study_dir}
            result = runner.invoke(
                main,
                ["pull", "IXI", str(study_dir), "--nipoppy", "--force"],
            )

        assert result.exit_code == 0, result.output
        mock_run.assert_called_once()
        assert mock_run.call_args.kwargs["study_dir"] == str(study_dir)

    def test_bidsify_command_invokes_bidsify_ixi_study(self, tmp_path):
        runner = CliRunner()
        study_dir = tmp_path / "study"
        with patch("neurodatahub.cli.bidsify_ixi_study") as mock_bidsify:
            mock_bidsify.return_value = {"study_dir": study_dir}
            result = runner.invoke(
                main,
                ["bidsify", "IXI", str(study_dir), "--delete-archive"],
            )

        assert result.exit_code == 0, result.output
        mock_bidsify.assert_called_once()
        assert mock_bidsify.call_args.kwargs["delete_archive"] is True
