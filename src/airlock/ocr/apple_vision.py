"""Zero-copy Apple Vision OCR wrapper supporting direct CGImageRef input and span-level boxes."""

from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image

from airlock.coords import vision_norm_to_local_top_left
from airlock.ocr.span_mapper import merge_segments_into_lines
from airlock.types import OCRLine, OCRSegment


def pil_to_cgimage(pil_image: Image.Image) -> Any:
    """Convert a PIL Image directly into an uncompressed CoreGraphics CGImageRef (zero JPEG loss).

    Uses ``NSData`` + ``CGDataProviderCreateWithCFData`` so CoreFoundation owns the pixel
    buffer safely even when the CGImageRef is passed to background OCR threads.
    """
    import Quartz
    from Foundation import NSData

    rgba = pil_image.convert("RGBA")
    width, height = rgba.size
    raw_bytes = rgba.tobytes()
    cf_data = NSData.dataWithBytes_length_(raw_bytes, len(raw_bytes))
    provider = Quartz.CGDataProviderCreateWithCFData(cf_data)
    color_space = Quartz.CGColorSpaceCreateDeviceRGB()
    bitmap_info = Quartz.kCGImageAlphaPremultipliedLast | Quartz.kCGBitmapByteOrder32Big
    return Quartz.CGImageCreate(
        width,
        height,
        8,
        32,
        width * 4,
        color_space,
        bitmap_info,
        provider,
        None,
        False,
        Quartz.kCGRenderingIntentDefault,
    )


def numpy_bgr_to_cgimage(img_bgr: np.ndarray) -> Any:
    """Convert an OpenCV BGR uint8 NumPy image directly to CGImageRef without JPEG encoding."""
    if img_bgr.ndim == 2:
        rgb = np.stack([img_bgr, img_bgr, img_bgr], axis=-1)
    else:
        rgb = img_bgr[:, :, ::-1]
    pil_img = Image.fromarray(np.ascontiguousarray(rgb), mode="RGB")
    return pil_to_cgimage(pil_img)


class AppleVisionOCR:
    """Apple Vision VNRecognizeTextRequest engine with zero-copy CGImageRef path."""

    def __init__(
        self,
        accurate: bool = True,
        uses_language_correction: bool = True,
        minimum_text_height: float = 0.0,
        recognition_languages: list[str] | None = None,
    ) -> None:
        self.accurate = accurate
        self.uses_language_correction = uses_language_correction
        self.minimum_text_height = minimum_text_height
        self.recognition_languages = (
            list(recognition_languages) if recognition_languages is not None else ["en-US"]
        )

    def recognize_cgimage(
        self,
        cg_image: Any,
        logical_width: float | None = None,
        logical_height: float | None = None,
        frame_id: int = 0,
        accurate_override: bool | None = None,
    ) -> list[OCRLine]:
        """Run Apple Vision OCR directly on a CGImageRef and return merged OCRLines.

        Each returned OCRLine retains its transient ``VNRecognizedText`` candidate inside
        ``line.segments`` so downstream span-level redaction can invoke
        ``boundingBoxForRange_error_`` without re-running OCR. Call
        ``release_line_candidates(lines)`` once span boxes have been extracted.
        """
        if cg_image is None:
            return []

        import objc
        import Quartz
        import Vision

        px_w = float(Quartz.CGImageGetWidth(cg_image))
        px_h = float(Quartz.CGImageGetHeight(cg_image))
        out_w = float(logical_width) if logical_width is not None else px_w
        out_h = float(logical_height) if logical_height is not None else px_h
        if out_w <= 0 or out_h <= 0:
            return []

        segments: list[OCRSegment] = []
        use_accurate = self.accurate if accurate_override is None else accurate_override

        with objc.autorelease_pool():
            req = Vision.VNRecognizeTextRequest.alloc().init()
            req.setRecognitionLevel_(
                Vision.VNRequestTextRecognitionLevelAccurate
                if use_accurate
                else Vision.VNRequestTextRecognitionLevelFast
            )
            req.setUsesLanguageCorrection_(bool(self.uses_language_correction))
            if self.minimum_text_height > 0.0:
                req.setMinimumTextHeight_(float(self.minimum_text_height))
            if self.recognition_languages:
                req.setRecognitionLanguages_(list(self.recognition_languages))

            handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
                cg_image, None
            )
            ok, err = handler.performRequests_error_([req], None)
            if not ok or err is not None:
                return []

            observations = req.results() or []
            for obs in observations:
                top_candidates = obs.topCandidates_(1)
                if not top_candidates:
                    continue
                candidate = top_candidates[0]
                text = str(candidate.string())
                if not text.strip():
                    continue
                bbox = obs.boundingBox()
                box = vision_norm_to_local_top_left(
                    float(bbox.origin.x),
                    float(bbox.origin.y),
                    float(bbox.size.width),
                    float(bbox.size.height),
                    out_w,
                    out_h,
                )
                segments.append(
                    OCRSegment(
                        text=text,
                        char_start=0,
                        char_end=len(text),
                        box=box,
                        candidate=candidate,
                        confidence=float(candidate.confidence()),
                    )
                )

        return merge_segments_into_lines(segments, frame_id=frame_id)

    def recognize_pil(
        self,
        pil_image: Image.Image,
        frame_id: int = 0,
        logical_width: float | None = None,
        logical_height: float | None = None,
    ) -> list[OCRLine]:
        cg_image = pil_to_cgimage(pil_image)
        return self.recognize_cgimage(
            cg_image,
            logical_width=logical_width or float(pil_image.width),
            logical_height=logical_height or float(pil_image.height),
            frame_id=frame_id,
        )

    def recognize_numpy_bgr(
        self,
        img_bgr: np.ndarray,
        frame_id: int = 0,
        logical_width: float | None = None,
        logical_height: float | None = None,
    ) -> list[OCRLine]:
        cg_image = numpy_bgr_to_cgimage(img_bgr)
        h, w = img_bgr.shape[:2]
        return self.recognize_cgimage(
            cg_image,
            logical_width=logical_width or float(w),
            logical_height=logical_height or float(h),
            frame_id=frame_id,
        )
