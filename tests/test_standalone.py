import json
import subprocess
import sys
from pathlib import Path

from PIL import Image


SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT))

from scripts import detector, pipeline  # noqa: E402
from scripts.deidentify import (  # noqa: E402
    POLICY_VERSION,
    file_hash,
    redact_native_text,
    report_matches_run,
    source_name_terms,
)
from scripts.evaluate_labeled_set import evaluate_text_pair  # noqa: E402
from scripts.validate_skill import validate  # noqa: E402


def test_text_rules_mask_identity_and_preserve_clinical_text():
    text = (
        "姓名：张三 手机：13800138000 身份证号：11010519491231002X "
        "处方号：RX20250315001 银行卡：6222020202020202026 诊断：高血压"
    )
    redacted, detections, residuals = redact_native_text(text)

    assert detections >= 5
    assert residuals == 0
    assert "张三" not in redacted
    assert "13800138000" not in redacted
    assert "11010519491231002X" not in redacted
    assert "RX20250315001" not in redacted
    assert "6222020202020202026" not in redacted
    assert "高血压" in redacted


def test_padded_labels_with_spaces_still_mask_values():
    redacted, _, _ = redact_native_text("姓    名：张三  性　　别：女  病 历 号：A123456  诊断：高血压")
    assert "张三" not in redacted
    assert "A123456" not in redacted
    assert "女" in redacted and "高血压" in redacted

    layouts = [
        [{"text": "姓    名：张三", "box": [40, 120, 200, 140]}],
        [{"text": "姓", "box": [40, 120, 58, 140]}, {"text": "名：张三", "box": [95, 120, 200, 140]}],
        [{"text": "姓    名：", "box": [40, 120, 130, 140]}, {"text": "张三", "box": [140, 120, 180, 140]}],
    ]
    for records in layouts:
        detections = detector.detect(records, image_size=(1200, 854))
        name_boxes = [item["box"] for item in detections if item["entity"] == "NAME"]
        assert name_boxes
        assert all(box[0] >= 95 for box in name_boxes)


def test_staff_name_label_with_spaces_is_not_masked_as_patient():
    records = [{"text": "随访医生姓 名：李四", "box": [40, 120, 220, 140]}]
    detections = detector.detect(records, image_size=(1200, 854))
    assert not any(item["entity"] == "NAME" for item in detections)


def test_medical_report_order_number_is_masked_even_when_partially_obscured():
    records = [{"text": "单号：202 ***** 281", "box": [10, 10, 250, 40]}]

    detections = detector.detect(records, image_size=(300, 200))

    assert any(item["entity"] == "MEDICAL_ID" for item in detections)


def test_unlabeled_text_bank_card_requires_luhn():
    redacted, detections, residuals = redact_native_text(
        "付款号 6222020202020202026；订单号 6222020202020202027"
    )

    assert detections == 1
    assert residuals == 0
    assert "6222020202020202026" not in redacted
    assert "6222020202020202027" in redacted


def test_detector_reassembles_split_phone_and_maps_back_to_boxes():
    records = [
        {"text": "患者电话", "box": [10, 10, 80, 30]},
        {"text": "138", "box": [90, 10, 120, 30]},
        {"text": "0013", "box": [124, 10, 164, 30]},
        {"text": "8000", "box": [168, 10, 208, 30]},
    ]
    detections = detector.detect(records, image_size=(500, 300))

    assert any(item["entity"] == "PHONE" for item in detections)
    phone_boxes = [item["box"] for item in detections if item["entity"] == "PHONE"]
    assert all(box[0] >= 90 for box in phone_boxes)


def test_north_american_phone_is_masked_in_images_and_native_text():
    records = [{"text": "Contact (212) 555-1234", "box": [10, 10, 260, 35]}]

    detections = detector.detect(records, image_size=(500, 300))
    redacted, count, residuals = redact_native_text("Contact (212) 555-1234")

    assert any(item["entity"] == "PHONE" for item in detections)
    assert count == 1
    assert residuals == 0
    assert "555-1234" not in redacted


def test_report_footer_staff_label_is_not_treated_as_viewer_identity():
    records = [
        {"text": "送检医生董藏", "box": [95, 800, 230, 834]},
        {"text": "张三医生", "box": [100, 8, 200, 36]},
    ]

    detections = detector.detect(records, image_size=(1280, 960))
    ui_indexes = {
        item["record_index"] for item in detections if item["source"] == "ui-name-before-role"
    }

    assert 0 not in ui_indexes
    assert 1 in ui_indexes


def test_english_laboratory_identity_block_masks_patient_but_preserves_doctor():
    records = [
        {"text": "LABORATORY REPORT", "box": [240, 94, 380, 108]},
        {"text": "Name", "box": [47, 113, 85, 129]},
        {"text": "Ana Betz", "box": [102, 113, 160, 128]},
        {"text": "Patient ID PAC001", "box": [387, 113, 488, 128]},
        {"text": "Age 25y 10m 26d", "box": [329, 127, 432, 147]},
        {"text": "Sex Female", "box": [463, 131, 533, 145]},
        {"text": "Date", "box": [47, 131, 79, 146]},
        {"text": "2011-08-25 08:32", "box": [103, 131, 201, 145]},
        {"text": "Doctor", "box": [47, 149, 89, 163]},
        {"text": "Cameron Cordara", "box": [103, 149, 199, 162]},
        {"text": "Test id B165AAF4", "box": [448, 149, 550, 162]},
        {"text": "Test id : B165AAF4", "box": [367, 626, 479, 641]},
    ]

    detections = detector.detect(records, image_size=(600, 653))
    detected_indexes = {item["record_index"] for item in detections}

    assert {2, 3, 4, 5, 10, 11}.issubset(detected_indexes)
    assert 6 not in detected_indexes
    assert 7 not in detected_indexes
    assert 8 not in detected_indexes
    assert 9 not in detected_indexes


def test_medical_identifier_labels_mask_values_and_preserve_nearby_batch_number():
    records = [
        {"text": "处方号：RX20250315001", "box": [10, 10, 230, 35]},
        {"text": "医保卡号：YB202500123456", "box": [10, 45, 270, 70]},
        {"text": "检验单号", "box": [10, 80, 90, 105]},
        {"text": "LAB20250315001", "box": [100, 80, 260, 105]},
        {"text": "药品批号：LOT20250315001", "box": [10, 120, 270, 145]},
        {"text": "发票号码01425472", "box": [10, 155, 230, 180]},
    ]

    detections = detector.detect(records, image_size=(600, 400))
    medical_indexes = {
        item["record_index"] for item in detections if item["entity"] == "MEDICAL_ID"
    }

    assert {0, 1, 3, 5}.issubset(medical_indexes)
    assert 4 not in medical_indexes


def test_header_year_serial_medical_id_is_masked_but_dates_are_preserved():
    records = [
        {"text": "某医院临床病理诊断报告", "box": [90, 10, 360, 40]},
        {"text": "2024-53821", "box": [420, 45, 540, 70]},
        {"text": "报告日期：2024-05-18", "box": [400, 100, 570, 125]},
    ]

    detections = detector.detect(records, image_size=(800, 1000))
    medical_indexes = {
        item["record_index"] for item in detections if item["entity"] == "MEDICAL_ID"
    }

    assert 1 in medical_indexes
    assert 2 not in medical_indexes


def test_bank_card_requires_luhn_and_supports_split_ocr_boxes():
    records = [
        {"text": "银行卡号", "box": [10, 10, 90, 35]},
        {"text": "622202", "box": [100, 10, 170, 35]},
        {"text": "020202", "box": [175, 10, 245, 35]},
        {"text": "0202026", "box": [250, 10, 330, 35]},
        {"text": "订单号：6222020202020202027", "box": [10, 55, 330, 80]},
    ]

    detections = detector.detect(records, image_size=(600, 400))
    bank_indexes = {
        item["record_index"] for item in detections if item["entity"] == "BANK_CARD"
    }

    assert {1, 2, 3}.issubset(bank_indexes)
    assert 4 not in bank_indexes


def test_labeled_bank_card_masks_even_when_ocr_breaks_luhn_checksum():
    records = [
        {"text": "银行卡号：6222020202020202027", "box": [10, 10, 330, 35]},
    ]

    detections = detector.detect(records, image_size=(600, 400))

    assert any(item["entity"] == "BANK_CARD" for item in detections)


class SequenceOCR:
    def __init__(self):
        self.calls = 0

    def records(self, image):
        self.calls += 1
        if self.calls <= 2:
            return [{"text": "电话：13800138000", "box": [20, 20, 220, 45], "score": 0.99}]
        return []


def test_pipeline_performs_second_pass_and_returns_no_raw_text():
    result = pipeline.redact_image(
        Image.new("RGB", (400, 200), "white"),
        SequenceOCR(),
        max_rounds=2,
        auto_rotate=False,
    )

    assert result["rounds"] == 2
    assert result["residual_detections"] == 0
    assert result["manual_review"] == []
    assert all("text" not in detection for round_item in result["audit_rounds"] for detection in round_item["detections"])


class IrregularGeometryOCR:
    def records(self, image):
        heights = (8, 9, 10, 11, 18, 24, 31, 40)
        return [
            {
                "text": f"临床内容{index}",
                "box": [10, index * 45, 150, index * 45 + height],
                "score": 0.95,
            }
            for index, height in enumerate(heights)
        ]


def test_irregular_text_geometry_requires_manual_review_without_extra_masking():
    result = pipeline.redact_image(
        Image.new("RGB", (400, 400), "white"),
        IrregularGeometryOCR(),
        max_rounds=2,
        auto_rotate=False,
    )

    assert result["detections"] == 0
    assert result["residual_detections"] == 0
    assert [item["reason"] for item in result["manual_review"]] == [
        "irregular_text_geometry_requires_review"
    ]


class LargeHandwritingGeometryOCR:
    def records(self, image):
        return [
            {
                "text": f"uncertain handwritten line {index}",
                "box": [10, index * 40, 300, index * 40 + 30],
                "score": 0.8,
            }
            for index in range(8)
        ]


def test_large_handwriting_geometry_requires_manual_review_when_ocr_finds_no_pii():
    result = pipeline.redact_image(
        Image.new("RGB", (400, 400), "white"),
        LargeHandwritingGeometryOCR(),
        max_rounds=2,
        auto_rotate=False,
    )

    assert result["detections"] == 0
    assert result["residual_detections"] == 0
    assert [item["reason"] for item in result["manual_review"]] == [
        "large_text_geometry_requires_review"
    ]


class DenseUnstructuredOCR:
    def records(self, image):
        return [
            {
                "text": f"uncertain cursive row {index}",
                "box": [10, index * 12, 300, index * 12 + 10],
                "score": 0.72,
            }
            for index in range(20)
        ]


def test_dense_unstructured_low_confidence_text_requires_manual_review():
    result = pipeline.redact_image(
        Image.new("RGB", (400, 400), "white"),
        DenseUnstructuredOCR(),
        max_rounds=2,
        auto_rotate=False,
    )

    assert result["detections"] == 0
    assert result["residual_detections"] == 0
    assert [item["reason"] for item in result["manual_review"]] == [
        "unstructured_low_confidence_text_requires_review"
    ]


class EnglishPatientRegisterOCR:
    def records(self, image):
        return [
            {"text": "REGISTER", "box": [100, 20, 220, 45], "score": 0.99},
            {"text": "DATE OF ADMISSION", "box": [20, 70, 130, 95], "score": 0.99},
            {"text": "NAME OF PATIENT", "box": [160, 70, 300, 95], "score": 0.99},
            {"text": "unreadable handwriting", "box": [160, 110, 300, 135], "score": 0.90},
        ]


def test_english_patient_register_requires_manual_review_when_names_are_unreadable():
    result = pipeline.redact_image(
        Image.new("RGB", (400, 400), "white"),
        EnglishPatientRegisterOCR(),
        max_rounds=2,
        auto_rotate=False,
    )

    assert result["detections"] > 0
    assert "english_patient_register_requires_review" in {
        item["reason"] for item in result["manual_review"]
    }


def test_english_patient_register_masks_name_column_and_preserves_other_columns():
    records = [
        {"text": "REGISTER", "box": [100, 20, 220, 45]},
        {"text": "DATE OF ADMISSION", "box": [20, 70, 130, 95]},
        {"text": "NAME OF PATIENT", "box": [160, 70, 300, 95]},
        {"text": "Robert Armstrong", "box": [165, 110, 295, 135]},
        {"text": "March 17", "box": [25, 110, 100, 135]},
        {"text": "Sciatica", "box": [330, 110, 390, 135]},
    ]

    detections = detector.detect(records, image_size=(400, 400))
    register_names = [
        item for item in detections
        if item["source"] == "english-patient-register-column"
    ]

    assert [item["record_index"] for item in register_names] == [3]


def test_english_cbc_header_masks_patient_identity_and_preserves_clinicians():
    records = [
        {"text": "Mr. Rajesh Varma", "box": [20, 10, 150, 28]},
        {"text": "Age / Sex", "box": [20, 35, 75, 50]},
        {"text": ": 26 YRS / M", "box": [85, 35, 160, 50]},
        {"text": "Reg. no.", "box": [20, 60, 75, 75]},
        {"text": ": 1028", "box": [85, 60, 130, 75]},
        {"text": "Collected at : 123 MG Road, Pune 411001", "box": [20, 80, 300, 95]},
        {"text": "HAEMATOLOGY", "box": [220, 105, 340, 125]},
        {"text": "COMPLETE BLOOD COUNT (CBC)", "box": [180, 130, 400, 150]},
        {"text": "Referred by: Dr. Aditya Thakur", "box": [20, 52, 220, 65]},
        {"text": "Registered on: 03/03/2025", "box": [350, 35, 520, 50]},
    ]

    detections = detector.detect(records, image_size=(600, 700))
    detected_indexes = {item["record_index"] for item in detections}

    assert {0, 2, 4, 5}.issubset(detected_indexes)
    assert 8 not in detected_indexes
    assert 9 not in detected_indexes


def test_english_prescription_masks_inline_patient_fields_only():
    records = [
        {"text": "Name: ASHVIKA", "box": [20, 80, 140, 100]},
        {"text": "Age, Gender: 4 yrs / F", "box": [20, 105, 180, 125]},
        {"text": "Clinical Description:", "box": [20, 145, 170, 165]},
        {"text": "Advice:", "box": [20, 200, 80, 220]},
        {"text": "Syp CALPOL 4 ml", "box": [30, 230, 180, 250]},
        {"text": "Dr. Nirmal Narayanan", "box": [20, 20, 180, 40]},
        {"text": "Reg. No.: 52547", "box": [200, 40, 320, 60]},
    ]

    detections = detector.detect(records, image_size=(400, 400))
    detected_indexes = {item["record_index"] for item in detections}

    assert {0, 1}.issubset(detected_indexes)
    assert 4 not in detected_indexes
    assert 5 not in detected_indexes
    assert 6 not in detected_indexes


def test_source_name_terms_only_uses_strong_filename_or_directory_hints(tmp_path):
    root = tmp_path / "materials"
    source = root / "张三" / "张三住院病历.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"synthetic")

    terms = source_name_terms(source, root)

    assert terms == ("张三",)


def test_reports_do_not_contain_original_sensitive_value():
    report = {"entity": "PHONE", "source": "regex", "box": [1, 2, 3, 4], "finding_hash": "abc"}
    serialized = json.dumps(report, ensure_ascii=False)
    assert "13800138000" not in serialized


def test_labeled_evaluation_detects_detector_blind_spots_without_raw_values():
    sensitive, preserved = evaluate_text_pair(
        "姓名：贾敏 处方号：RX20250315001 药品：阿莫西林",
        "处方号：RX20250315001 药品：阿莫西林",
        {"NAME": ["贾敏"], "MEDICAL_ID": ["RX20250315001"]},
        {"CLINICAL_TEXT": ["阿莫西林"]},
    )

    assert [item["status"] for item in sensitive] == ["removed", "residual"]
    assert [item["status"] for item in preserved] == ["retained"]
    assert "贾敏" not in json.dumps(sensitive, ensure_ascii=False)
    assert "RX20250315001" not in json.dumps(sensitive, ensure_ascii=False)


def test_labeled_evaluation_flags_mostly_visible_identifier_as_partial():
    sensitive, _ = evaluate_text_pair(
        "处方号：RX20250315001",
        "处方号：RX2025031500",
        {"MEDICAL_ID": ["RX20250315001"]},
    )

    assert sensitive[0]["status"] == "suspicious_partial"


def test_resume_cache_requires_current_policy_and_ocr_configuration(tmp_path):
    artifact = tmp_path / "redacted.png"
    artifact.write_bytes(b"synthetic-redacted-image")
    report = {
        "source_hash": "source",
        "source_context_hash": "context",
        "artifact_hash": file_hash(artifact),
        "policy_version": POLICY_VERSION,
        "ocr_model": "PP-OCRv6_medium",
        "max_rounds": 2,
    }

    assert report_matches_run(
        report, "source", "context", artifact, "PP-OCRv6_medium", 2
    )
    assert not report_matches_run(
        {**report, "policy_version": "old"},
        "source",
        "context",
        artifact,
        "PP-OCRv6_medium",
        2,
    )
    assert not report_matches_run(
        report, "source", "context", artifact, "PP-OCRv6_tiny", 2
    )


def test_cli_redacts_text_into_an_isolated_output_directory(tmp_path):
    source = tmp_path / "input" / "record.txt"
    source.parent.mkdir()
    source.write_text("姓名：张三 电话：13800138000 诊断：高血压", encoding="utf-8")
    output = tmp_path / "run"

    completed = subprocess.run(
        [
            sys.executable,
            str(SKILL_ROOT / "scripts" / "deidentify.py"),
            "--input",
            str(source),
            "--output-dir",
            str(output),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    status = json.loads(completed.stdout)
    [artifact] = (output / "redacted_files").glob("doc_0001.txt")
    protected = artifact.read_text(encoding="utf-8")
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))

    assert status["documents"] == 1
    assert status["residual_detections"] == 0
    assert summary["items"][0]["source_hash"]
    assert "张三" not in protected
    assert "13800138000" not in protected
    assert "高血压" in protected


def test_agent_skill_layout_is_self_validating():
    assert validate() == []
