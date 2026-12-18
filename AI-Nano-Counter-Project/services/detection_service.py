from __future__ import annotations

from pathlib import Path

from ai.detector import detect_image, get_valid_detections


class DetectionService:
    def __init__(
        self,
        confidence: float,
        image_size: int,
        nms_iou: float,
        detector=None,
        valid_detections=None,
    ):
        self.confidence = confidence
        self.image_size = image_size
        self.nms_iou = nms_iou
        self.detector = detector or detect_image
        self.valid_detections = valid_detections or get_valid_detections

    def detect(
        self,
        source: str | Path | bytes,
        output_path: str | Path | None = None,
        *,
        save_output: bool = True,
    ):
        if save_output:
            results = self.detector(
                source,
                output_path=output_path,
                confidence=self.confidence,
                image_size=self.image_size,
                nms_iou=self.nms_iou,
            )
        else:
            results = self.detector(
                source,
                output_path=output_path,
                confidence=self.confidence,
                image_size=self.image_size,
                nms_iou=self.nms_iou,
                save_output=False,
            )
        detections = self.valid_detections(results[0], self.confidence)
        return results, detections

    def detect_bytes(self, source: bytes):
        results, detections = self.detect(source, save_output=False)
        annotated_image = getattr(results[0], "annotated_image_bytes", None)
        if not isinstance(annotated_image, bytes) or not annotated_image:
            raise RuntimeError("The detector did not return annotated image bytes.")
        return results, detections, annotated_image
