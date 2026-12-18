"""Compare confidence cutoffs on a labeled Ultralytics detection dataset."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from ultralytics import YOLO
from ultralytics.data.utils import check_det_dataset, img2label_paths


DEFAULT_THRESHOLDS = (0.20, 0.25, 0.35, 0.45, 0.60)
DEFAULT_IMAGE_SIZES = (960, 1280, 1536)
DEFAULT_NMS_IOUS = (0.40, 0.45, 0.50)
IMAGE_SUFFIXES = {".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}


def _normalise_label(label: str) -> str:
    return " ".join(label.replace("_", " ").casefold().split())


def _collect_images(source: str | Path | list[str | Path]) -> list[Path]:
    sources = source if isinstance(source, list) else [source]
    images = []
    for value in sources:
        path = Path(value)
        if path.is_dir():
            images.extend(
                candidate
                for candidate in path.rglob("*")
                if candidate.is_file() and candidate.suffix.lower() in IMAGE_SUFFIXES
            )
        elif path.suffix.lower() == ".txt" and path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                entry = line.strip()
                if not entry:
                    continue
                image_path = Path(entry)
                if not image_path.is_absolute():
                    image_path = path.parent / image_path
                images.append(image_path)
        elif path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
            images.append(path)
        else:
            raise FileNotFoundError(f"Validation image source does not exist: {path}")
    result = sorted(set(path.resolve() for path in images))
    if not result:
        raise ValueError("The validation split contains no supported image files.")
    missing = [path for path in result if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Validation image does not exist: {missing[0]}")
    return result


def _class_id_mapping(dataset_names, model_names) -> dict[int, int]:
    if isinstance(dataset_names, dict):
        dataset_entries = dataset_names.items()
    elif isinstance(dataset_names, list):
        dataset_entries = enumerate(dataset_names)
    else:
        raise ValueError("Dataset YAML must define class names as a list or mapping.")

    model_entries = (
        model_names.items() if isinstance(model_names, dict)
        else enumerate(model_names)
    )
    model_ids_by_name = {
        _normalise_label(str(name)): int(class_id)
        for class_id, name in model_entries
    }
    mapping = {}
    for class_id, name in dataset_entries:
        model_class_id = model_ids_by_name.get(_normalise_label(str(name)))
        if model_class_id is None:
            raise ValueError(
                f"Validation class {name!r} is not present in the model's labels."
            )
        dataset_class_id = int(class_id)
        if dataset_class_id != model_class_id:
            raise ValueError(
                f"Validation class {name!r} uses ID {dataset_class_id}, but the "
                f"model uses ID {model_class_id}. Keep dataset class IDs aligned "
                "with the model's class IDs to measure mAP correctly."
            )
        mapping[dataset_class_id] = model_class_id
    return mapping


def _read_ground_truth(label_path: Path, class_mapping, image_shape):
    if not label_path.is_file():
        raise FileNotFoundError(
            f"Missing validation label file {label_path}; every validation image "
            "must have a correctly labeled YOLO-format .txt file (empty is valid "
            "for an image with no objects)."
        )

    height, width = image_shape
    ground_truth = []
    for line_number, line in enumerate(
        label_path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5:
            raise ValueError(
                f"Expected class and normalized xywh on "
                f"{label_path}:{line_number}."
            )
        try:
            dataset_class = int(float(fields[0]))
            center_x, center_y, box_width, box_height = map(float, fields[1:])
        except ValueError as error:
            raise ValueError(
                f"Invalid YOLO label at {label_path}:{line_number}."
            ) from error
        normalized = (center_x, center_y, box_width, box_height)
        if (
            dataset_class not in class_mapping
            or not np.isfinite(normalized).all()
            or not 0 <= center_x <= 1
            or not 0 <= center_y <= 1
            or not 0 < box_width <= 1
            or not 0 < box_height <= 1
        ):
            raise ValueError(
                f"Out-of-range or unsupported YOLO label at "
                f"{label_path}:{line_number}."
            )
        x1 = (center_x - box_width / 2) * width
        y1 = (center_y - box_height / 2) * height
        x2 = (center_x + box_width / 2) * width
        y2 = (center_y + box_height / 2) * height
        ground_truth.append((class_mapping[dataset_class], (x1, y1, x2, y2)))
    return ground_truth


def _box_iou(first, second) -> float:
    x1 = max(first[0], second[0])
    y1 = max(first[1], second[1])
    x2 = min(first[2], second[2])
    y2 = min(first[3], second[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    first_area = max(0.0, first[2] - first[0]) * max(0.0, first[3] - first[1])
    second_area = max(0.0, second[2] - second[0]) * max(
        0.0, second[3] - second[1]
    )
    union = first_area + second_area - intersection
    return intersection / union if union else 0.0


def _count_matches(predictions, ground_truth, confidence: float):
    kept = sorted(
        predictions,
        key=lambda prediction: prediction[1],
        reverse=True,
    )
    matched_truth = set()
    true_positives = 0
    eligible_predictions = 0
    for class_id, score, box in kept:
        if score < confidence:
            continue
        eligible_predictions += 1
        candidates = [
            (index, _box_iou(box, truth_box))
            for index, (truth_class, truth_box) in enumerate(ground_truth)
            if truth_class == class_id and index not in matched_truth
        ]
        if candidates:
            best_index, best_iou = max(candidates, key=lambda candidate: candidate[1])
            if best_iou >= 0.5:
                matched_truth.add(best_index)
                true_positives += 1
    false_positives = eligible_predictions - true_positives
    false_negatives = len(ground_truth) - true_positives
    return true_positives, false_positives, false_negatives


def _threshold_metrics(samples, confidence: float):
    true_positives = false_positives = false_negatives = 0
    for predictions, ground_truth in samples:
        image_tp, image_fp, image_fn = _count_matches(
            predictions,
            ground_truth,
            confidence,
        )
        true_positives += image_tp
        false_positives += image_fp
        false_negatives += image_fn
    precision = (
        true_positives / (true_positives + false_positives)
        if true_positives + false_positives
        else 0.0
    )
    recall = (
        true_positives / (true_positives + false_negatives)
        if true_positives + false_negatives
        else 0.0
    )
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def main() -> None:
    project_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate YOLO11L on a correctly labeled Ultralytics validation "
            "dataset at several confidence cutoffs."
        )
    )
    parser.add_argument(
        "--data",
        type=Path,
        required=True,
        help="Ultralytics dataset YAML with a labeled val split.",
    )
    parser.add_argument(
        "--model",
        type=Path,
        default=project_root / "yolo11l.pt",
        help="YOLO weights file (defaults to the project's yolo11l.pt).",
    )
    parser.add_argument(
        "--imgsz",
        type=int,
        nargs="+",
        default=DEFAULT_IMAGE_SIZES,
        help="Image size(s) to compare (default: 960 1280 1536).",
    )
    parser.add_argument(
        "--iou",
        type=float,
        nargs="+",
        default=DEFAULT_NMS_IOUS,
        help="Inference NMS IoU cutoff(s) (default: 0.40 0.45 0.50).",
    )
    parser.add_argument(
        "--confidence-thresholds",
        type=float,
        nargs="+",
        default=DEFAULT_THRESHOLDS,
        help="Confidence cutoffs to evaluate (default: 0.20 0.25 0.35 0.45 0.60).",
    )
    args = parser.parse_args()

    if not args.data.is_file():
        parser.error(f"Dataset YAML does not exist: {args.data}")
    if not args.model.is_file():
        parser.error(f"YOLO weights do not exist: {args.model}")
    if any(image_size < 32 for image_size in args.imgsz):
        parser.error("Every --imgsz value must be at least 32.")
    if any(not 0 < nms_iou < 1 for nms_iou in args.iou):
        parser.error("Every --iou value must be greater than 0 and less than 1.")
    if any(not 0 < threshold <= 1 for threshold in args.confidence_thresholds):
        parser.error("Confidence thresholds must be greater than 0 and at most 1.")
    if not args.confidence_thresholds:
        parser.error("At least one confidence threshold is required.")

    dataset = check_det_dataset(str(args.data), autodownload=False)
    image_paths = _collect_images(dataset["val"])
    label_paths = [
        Path(path)
        for path in img2label_paths([str(image_path) for image_path in image_paths])
    ]
    model = YOLO(str(args.model))
    class_mapping = _class_id_mapping(dataset["names"], model.names)

    reports = []
    print("imgsz\tNMS IoU\tconf\tprecision\trecall\tF1\tmAP50\tmAP50-95")
    for image_size in args.imgsz:
        for nms_iou in args.iou:
            standard_metrics = model.val(
                data=str(args.data),
                conf=0.001,
                iou=nms_iou,
                imgsz=image_size,
                max_det=1000,
                agnostic_nms=False,
                plots=False,
                verbose=False,
                project=str(project_root / "runs" / "validation"),
                name=f"map_{image_size}_{nms_iou:.2f}",
                exist_ok=True,
            )
            map50 = float(standard_metrics.box.map50)
            map50_95 = float(standard_metrics.box.map)

            samples = []
            total_ground_truth = 0
            predictions = model.predict(
                source=[str(path) for path in image_paths],
                conf=min(args.confidence_thresholds),
                iou=nms_iou,
                imgsz=image_size,
                max_det=1000,
                augment=False,
                agnostic_nms=False,
                stream=True,
                verbose=False,
            )
            for label_path, result in zip(label_paths, predictions):
                ground_truth = _read_ground_truth(
                    label_path,
                    class_mapping,
                    result.orig_shape,
                )
                total_ground_truth += len(ground_truth)
                image_predictions = []
                if result.boxes is not None:
                    for class_id, score, box in zip(
                        result.boxes.cls.tolist(),
                        result.boxes.conf.tolist(),
                        result.boxes.xyxy.tolist(),
                    ):
                        image_predictions.append((
                            int(class_id),
                            float(score),
                            tuple(float(value) for value in box),
                        ))
                samples.append((image_predictions, ground_truth))

            if len(samples) != len(image_paths):
                raise RuntimeError(
                    "YOLO returned a different number of validation results "
                    "than input images."
                )
            if total_ground_truth == 0:
                raise ValueError(
                    "The validation split has no labeled objects; recall and "
                    "threshold selection cannot be measured."
                )

            for threshold in args.confidence_thresholds:
                precision, recall, f1 = _threshold_metrics(samples, threshold)
                report = {
                    "image_size": image_size,
                    "nms_iou": nms_iou,
                    "threshold": threshold,
                    "precision": precision,
                    "recall": recall,
                    "f1": f1,
                    "map50": map50,
                    "map50_95": map50_95,
                }
                reports.append(report)
                print(
                    f"{image_size}\t{nms_iou:.2f}\t{threshold:.2f}"
                    f"\t{precision:.4f}\t{recall:.4f}\t{f1:.4f}"
                    f"\t{map50:.4f}\t{map50_95:.4f}"
                )

    best = max(
        reports,
        key=lambda row: (
            row["f1"],
            row["precision"],
            row["threshold"],
            -row["image_size"],
            -abs(row["nms_iou"] - 0.45),
        ),
    )
    print(
        "Candidate configuration by validation F1: "
        f"imgsz={best['image_size']}, NMS IoU={best['nms_iou']:.2f}, "
        f"confidence={best['threshold']:.2f}"
    )
    print(
        "P/R use one-to-one class-aware matching at IoU 0.50 and the indicated "
        "confidence cutoff. mAP50/mAP50-95 are standard dataset validation "
        "metrics at conf=0.001 for each image-size/NMS configuration."
    )
    print(
        "Use the candidate only if this validation set represents your deployment "
        "images; detection confidence is not the same as precision or accuracy."
    )


if __name__ == "__main__":
    main()
