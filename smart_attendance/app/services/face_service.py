"""
Real OpenCV Face Detection & Recognition Module (YuNet + SFace).

Architecture:
- Strictly requires OpenCV (`cv2`) and NumPy — there is NO Pillow pixel-matching fallback.
- Primary engine (`opencv-yunet-sface`):
    1. Detection: OpenCV `FaceDetectorYN` (YuNet ONNX) detects faces and 5 facial landmarks,
       strictly rejecting frames with 0 faces or multiple faces (>1).
    2. Alignment & Embedding: OpenCV `FaceRecognizerSF` (SFace ONNX) aligns the detected face
       and computes a genuine 128-dimensional facial identity embedding.
    3. Verification: Computes exact cosine similarity between the stored enrolled 128-D
       embedding and the live capture's 128-D embedding using `FaceRecognizerSF.match`.
       (Official OpenCV SFace cosine threshold is 0.363; default app threshold is 0.40.)
- No fake or hardcoded similarity scores are ever generated.
- Prototype limitations: Severe backlighting, heavy occlusion, extreme angles, or printed
  photo spoofing can still affect verification; advanced liveness anti-spoofing is future work.
"""

import base64
import binascii
import json
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

try:
    import cv2
    import numpy as np

    _HAS_OPENCV = True
except ImportError:
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]
    _HAS_OPENCV = False


DEFAULT_MODELS_DIR = Path(__file__).resolve().parent.parent / "models_data"
YUNET_FILENAME = "face_detection_yunet_2023mar.onnx"
SFACE_FILENAME = "face_recognition_sface_2021dec.onnx"

_MODEL_LOCK = threading.Lock()
_CACHED_SFACE_PATH: str | None = None
_CACHED_SFACE_RECOGNIZER = None


@dataclass
class FaceEnrollmentResult:
    success: bool
    encoding_json: str | None
    saved_path: str | None
    samples_used: int
    engine: str
    message: str


@dataclass
class FaceVerificationResult:
    passed: bool
    confidence: float
    threshold: float
    engine: str
    message: str


def _ensure_opencv_ready(
    models_dir: str | Path | None = None,
) -> tuple[Path | None, Path | None, str | None]:
    if not _HAS_OPENCV or cv2 is None or np is None:
        return (
            None,
            None,
            (
                "OpenCV (opencv-contrib-python) is not installed in the active Python environment. "
                "Run the app using smart_attendance\\venv\\Scripts\\python.exe."
            ),
        )

    base = Path(models_dir) if models_dir else DEFAULT_MODELS_DIR
    yunet_path = base / YUNET_FILENAME
    sface_path = base / SFACE_FILENAME

    if not yunet_path.is_file() or not sface_path.is_file():
        return (
            None,
            None,
            f"Required OpenCV face models ({YUNET_FILENAME}, {SFACE_FILENAME}) were not found in {base}.",
        )
    return yunet_path, sface_path, None


def _get_sface_recognizer(sface_path: Path):
    global _CACHED_SFACE_PATH, _CACHED_SFACE_RECOGNIZER
    assert cv2 is not None
    path_str = str(sface_path)
    with _MODEL_LOCK:
        if _CACHED_SFACE_RECOGNIZER is None or _CACHED_SFACE_PATH != path_str:
            _CACHED_SFACE_RECOGNIZER = cv2.FaceRecognizerSF.create(path_str, "")
            _CACHED_SFACE_PATH = path_str
        return _CACHED_SFACE_RECOGNIZER


def _decode_bgr_image(image_input: str | bytes):
    """Decode a base64 data URI or raw image bytes into an OpenCV BGR ndarray."""
    assert cv2 is not None and np is not None
    if isinstance(image_input, str):
        raw_str = image_input.strip()
        if "," in raw_str and raw_str.lower().startswith("data:"):
            raw_str = raw_str.split(",", 1)[1]
        image_bytes = base64.b64decode(raw_str)
    else:
        image_bytes = image_input

    # Use Pillow first to honor EXIF orientation cleanly, then convert RGB -> BGR
    pil_img = Image.open(BytesIO(image_bytes))
    pil_img = ImageOps.exif_transpose(pil_img).convert("RGB")
    rgb_arr = np.asarray(pil_img, dtype=np.uint8)
    bgr_arr = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2BGR)
    return bgr_arr


def _detect_single_face_yunet(bgr_img, yunet_path: Path):
    """
    Detect faces using OpenCV YuNet (FaceDetectorYN).
    Returns (face_row, None) when exactly one clear face is detected,
    or (None, error_message) when 0 faces, multiple faces, or poor quality is found.
    """
    assert cv2 is not None and np is not None
    h, w = bgr_img.shape[:2]
    if w < 100 or h < 100:
        return None, "Captured image resolution is too low. Ensure your webcam is active."

    # Resize very large images down so YuNet stays fast and consistent
    max_side = 960
    scale = 1.0
    working = bgr_img
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        working = cv2.resize(bgr_img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

    wh, ww = working.shape[:2]
    detector = cv2.FaceDetectorYN.create(
        str(yunet_path),
        "",
        (ww, wh),
        score_threshold=0.72,
        nms_threshold=0.30,
        top_k=10,
    )
    _, raw_faces = detector.detect(working)

    valid_faces = []
    if raw_faces is not None and len(raw_faces) > 0:
        for row in raw_faces:
            fw, fh = float(row[2]), float(row[3])
            score = float(row[14])
            if score >= 0.72 and fw >= 45 and fh >= 45:
                valid_faces.append(row)

    if len(valid_faces) == 0:
        return (
            None,
            "No face detected. Position your face clearly inside the oval guide in good lighting.",
        )

    if len(valid_faces) > 1:
        return (
            None,
            (
                f"Multiple faces detected ({len(valid_faces)} faces in frame). "
                "Only one student should be visible during capture."
            ),
        )

    face_row = valid_faces[0].copy()

    # Validate lighting and sharpness on the actual detected face bounding box
    x1 = max(0, int(face_row[0]))
    y1 = max(0, int(face_row[1]))
    x2 = min(ww, int(face_row[0] + face_row[2]))
    y2 = min(wh, int(face_row[1] + face_row[3]))
    face_roi = working[y1:y2, x1:x2]
    if face_roi.size == 0:
        return None, "Detected face region was clipped at the frame edge. Please center your face."

    gray_roi = cv2.cvtColor(face_roi, cv2.COLOR_BGR2GRAY)
    mean_brightness = float(np.mean(gray_roi))
    lap_var = float(cv2.Laplacian(gray_roi, cv2.CV_64F).var())

    if mean_brightness < 30.0:
        return None, "Face is too dark for reliable verification. Please improve lighting and retry."
    if mean_brightness > 242.0:
        return None, "Face is overexposed. Avoid strong direct light behind or on your face."
    if lap_var < 12.0:
        return None, "Captured face image is too blurry. Hold still and recapture."

    # Map coordinates back to original image if resized
    if scale != 1.0:
        inv = 1.0 / scale
        face_row[:14] = face_row[:14] * inv

    return face_row, None


def _extract_sface_embedding(bgr_img, face_row, sface_path: Path):
    """Align face using YuNet 5-point landmarks and extract 128-D SFace embedding."""
    assert cv2 is not None and np is not None
    recognizer = _get_sface_recognizer(sface_path)
    aligned = recognizer.alignCrop(bgr_img, face_row)
    feature = recognizer.feature(aligned)
    vec = np.asarray(feature, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vec))
    if norm > 1e-8:
        vec = vec / norm
    return vec, aligned


def enroll_face_images(
    images: Sequence[str | bytes],
    student_id: int,
    storage_dir: str | Path,
    models_dir: str | Path | None = None,
) -> FaceEnrollmentResult:
    """
    Enroll a student from 1..3 live webcam captures using OpenCV YuNet + SFace.
    - Rejects any capture with 0 faces or multiple faces.
    - Verifies multiple captures belong to the same person before averaging embeddings.
    - Saves the aligned reference face privately outside /static.
    """
    yunet_path, sface_path, setup_err = _ensure_opencv_ready(models_dir)
    if setup_err or yunet_path is None or sface_path is None:
        return FaceEnrollmentResult(
            success=False,
            encoding_json=None,
            saved_path=None,
            samples_used=0,
            engine="unavailable",
            message=setup_err or "Face recognition engine is not configured.",
        )

    assert cv2 is not None and np is not None

    if not images:
        return FaceEnrollmentResult(
            success=False,
            encoding_json=None,
            saved_path=None,
            samples_used=0,
            engine="opencv-yunet-sface",
            message="Please capture at least one clear photo of your face.",
        )

    embeddings = []
    last_aligned = None

    for idx, raw_img in enumerate(images, start=1):
        try:
            bgr = _decode_bgr_image(raw_img)
        except (ValueError, TypeError, OSError, binascii.Error, UnidentifiedImageError):
            return FaceEnrollmentResult(
                success=False,
                encoding_json=None,
                saved_path=None,
                samples_used=0,
                engine="opencv-yunet-sface",
                message=f"Capture #{idx}: Unable to decode captured image. Please recapture.",
            )

        face_row, err = _detect_single_face_yunet(bgr, yunet_path)
        if err or face_row is None:
            return FaceEnrollmentResult(
                success=False,
                encoding_json=None,
                saved_path=None,
                samples_used=0,
                engine="opencv-yunet-sface",
                message=f"Capture #{idx}: {err}",
            )

        emb, aligned = _extract_sface_embedding(bgr, face_row, sface_path)

        # Ensure multi-capture enrollment samples come from the same student
        if embeddings:
            consistency = float(np.dot(embeddings[0], emb))
            if consistency < 0.30:
                return FaceEnrollmentResult(
                    success=False,
                    encoding_json=None,
                    saved_path=None,
                    samples_used=0,
                    engine="opencv-yunet-sface",
                    message=(
                        f"Capture #{idx} does not appear to match Capture #1 "
                        f"(consistency {round(max(0.0, consistency) * 100, 1)}%). "
                        "Please clear samples and capture the same student clearly."
                    ),
                )

        embeddings.append(emb)
        last_aligned = aligned

    # Average all 128-D embeddings and L2-normalize
    mean_emb = np.mean(np.stack(embeddings, axis=0), axis=0).astype(np.float32)
    norm = float(np.linalg.norm(mean_emb))
    if norm > 1e-8:
        mean_emb = mean_emb / norm

    # Save aligned reference face securely inside restricted storage_dir
    target_dir = Path(storage_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    file_path = target_dir / f"student_{student_id}_face.jpg"
    if last_aligned is not None:
        cv2.imwrite(str(file_path), last_aligned, [int(cv2.IMWRITE_JPEG_QUALITY), 90])

    payload = json.dumps(
        {
            "version": 2,
            "engine": "opencv-yunet-sface",
            "embedding": [round(float(v), 6) for v in mean_emb.tolist()],
        }
    )

    return FaceEnrollmentResult(
        success=True,
        encoding_json=payload,
        saved_path=str(file_path),
        samples_used=len(embeddings),
        engine="opencv-yunet-sface",
        message=(
            f"Face profile enrolled successfully using {len(embeddings)} verified capture(s) "
            "(OpenCV YuNet + SFace)."
        ),
    )


def verify_face_image(
    live_image: str | bytes | None,
    stored_encoding_json: str | None,
    threshold: float = 0.40,
    enabled: bool = True,
    models_dir: str | Path | None = None,
) -> FaceVerificationResult:
    """
    Verify a live webcam capture against a student's stored 128-D SFace embedding.
    Computes exact cosine similarity — never generates fake scores.
    """
    engine_name = "opencv-yunet-sface"

    if not enabled:
        return FaceVerificationResult(
            passed=True,
            confidence=0.0,
            threshold=threshold,
            engine="disabled",
            message="Face verification bypassed (disabled by administrator).",
        )

    yunet_path, sface_path, setup_err = _ensure_opencv_ready(models_dir)
    if setup_err or yunet_path is None or sface_path is None:
        return FaceVerificationResult(
            passed=False,
            confidence=0.0,
            threshold=threshold,
            engine="unavailable",
            message=setup_err or "Face recognition engine is not available.",
        )

    assert cv2 is not None and np is not None

    if not stored_encoding_json:
        return FaceVerificationResult(
            passed=False,
            confidence=0.0,
            threshold=threshold,
            engine=engine_name,
            message="Face profile not enrolled. Complete Face Enrollment before marking attendance.",
        )

    if not live_image:
        return FaceVerificationResult(
            passed=False,
            confidence=0.0,
            threshold=threshold,
            engine=engine_name,
            message="Live face capture is required. Allow camera access and capture your photo.",
        )

    try:
        stored_data = json.loads(stored_encoding_json)
        if stored_data.get("engine") != "opencv-yunet-sface" or "embedding" not in stored_data:
            return FaceVerificationResult(
                passed=False,
                confidence=0.0,
                threshold=threshold,
                engine=engine_name,
                message="Legacy face profile detected. Please re-enroll your face to update your biometric profile.",
            )
        enrolled_emb = np.asarray(stored_data["embedding"], dtype=np.float32).reshape(1, -1)
    except (ValueError, TypeError, KeyError):
        return FaceVerificationResult(
            passed=False,
            confidence=0.0,
            threshold=threshold,
            engine=engine_name,
            message="Stored face profile data is invalid. Please re-enroll your face.",
        )

    try:
        bgr = _decode_bgr_image(live_image)
    except (ValueError, TypeError, OSError, binascii.Error, UnidentifiedImageError):
        return FaceVerificationResult(
            passed=False,
            confidence=0.0,
            threshold=threshold,
            engine=engine_name,
            message="Unable to decode captured webcam image. Please recapture.",
        )

    face_row, err = _detect_single_face_yunet(bgr, yunet_path)
    if err or face_row is None:
        return FaceVerificationResult(
            passed=False,
            confidence=0.0,
            threshold=threshold,
            engine=engine_name,
            message=err or "No valid face detected in the captured image.",
        )

    live_vec, _ = _extract_sface_embedding(bgr, face_row, sface_path)
    live_emb = live_vec.reshape(1, -1)

    recognizer = _get_sface_recognizer(sface_path)
    raw_cosine = float(recognizer.match(enrolled_emb, live_emb, cv2.FaceRecognizerSF_FR_COSINE))
    similarity = round(max(0.0, min(1.0, raw_cosine)), 4)

    pct = round(similarity * 100, 1)
    req_pct = round(float(threshold) * 100, 1)

    if raw_cosine >= float(threshold):
        return FaceVerificationResult(
            passed=True,
            confidence=similarity,
            threshold=float(threshold),
            engine=engine_name,
            message=f"Face verified ({pct}% cosine similarity, required {req_pct}%).",
        )

    return FaceVerificationResult(
        passed=False,
        confidence=similarity,
        threshold=float(threshold),
        engine=engine_name,
        message=(
            f"Face verification failed ({pct}% cosine similarity, required {req_pct}%). "
            "Ensure good lighting, face the camera directly, and try again."
        ),
    )
