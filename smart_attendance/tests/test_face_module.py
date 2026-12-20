"""
Isolated unit tests for the real OpenCV YuNet + SFace face detection & recognition module.
Tests:
  - Real single-face enrollment & same-person verification (with lighting/crop shift)
  - Impostor (different person) rejection
  - Zero-face (no face) image rejection
  - Multiple-face (2 faces in one frame) rejection
  - Multi-capture consistency check (cannot enroll two different people in one profile)
"""

import base64
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.face_service import enroll_face_images, verify_face_image


def _pil_to_data_url(img: Image.Image) -> str:
    buf = BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=92)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def load_fixture_data_url(filename: str, brightness: float = 1.0, crop_margin: float = 0.0) -> str:
    img = Image.open(FIXTURES_DIR / filename).convert("RGB")
    if crop_margin > 0:
        w, h = img.size
        dx = int(w * crop_margin)
        dy = int(h * crop_margin)
        img = img.crop((dx, dy, w - dx, h - dy))
    if brightness != 1.0:
        img = ImageEnhance.Brightness(img).enhance(brightness)
    return _pil_to_data_url(img)


def make_two_faces_data_url() -> str:
    img_a = Image.open(FIXTURES_DIR / "student_a.png").convert("RGB").resize((320, 320))
    img_b = Image.open(FIXTURES_DIR / "student_b.png").convert("RGB").resize((320, 320))
    canvas = Image.new("RGB", (660, 340), (240, 240, 240))
    canvas.paste(img_a, (10, 10))
    canvas.paste(img_b, (330, 10))
    return _pil_to_data_url(canvas)


def make_no_face_data_url() -> str:
    img = Image.new("RGB", (480, 360), (210, 220, 230))
    draw = ImageDraw.Draw(img)
    draw.rectangle((40, 60, 200, 280), fill=(90, 120, 150))
    draw.ellipse((260, 100, 420, 260), fill=(180, 140, 100))
    return _pil_to_data_url(img)


class FaceModuleTests(unittest.TestCase):
    def test_enroll_and_verify_same_vs_different_person(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sample1 = load_fixture_data_url("student_a.png", brightness=1.0)
            sample2 = load_fixture_data_url("student_a.png", brightness=0.90, crop_margin=0.04)

            enroll_res = enroll_face_images([sample1, sample2], student_id=99, storage_dir=tmpdir)
            self.assertTrue(enroll_res.success, enroll_res.message)
            self.assertEqual(enroll_res.engine, "opencv-yunet-sface")
            self.assertEqual(enroll_res.samples_used, 2)
            assert enroll_res.encoding_json is not None
            assert enroll_res.saved_path is not None
            self.assertTrue(Path(enroll_res.saved_path).exists())

            # Same person with different brightness and slight zoom must pass
            live_same = load_fixture_data_url("student_a.png", brightness=1.12, crop_margin=0.06)
            verify_res = verify_face_image(live_same, enroll_res.encoding_json, threshold=0.40)
            self.assertTrue(verify_res.passed, verify_res.message)
            self.assertGreaterEqual(verify_res.confidence, 0.40)

            # Different person must be rejected
            live_other = load_fixture_data_url("student_b.png")
            mismatch_res = verify_face_image(live_other, enroll_res.encoding_json, threshold=0.40)
            self.assertFalse(mismatch_res.passed, mismatch_res.message)
            self.assertLess(mismatch_res.confidence, 0.40)

    def test_reject_no_face_image(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            no_face = make_no_face_data_url()
            res = enroll_face_images([no_face], student_id=101, storage_dir=tmpdir)
            self.assertFalse(res.success)
            self.assertIn("no face", res.message.lower())

    def test_reject_multiple_faces_image(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            two_faces = make_two_faces_data_url()
            res = enroll_face_images([two_faces], student_id=102, storage_dir=tmpdir)
            self.assertFalse(res.success)
            self.assertIn("multiple faces", res.message.lower())

    def test_reject_mismatched_multi_sample_enrollment(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            img_a = load_fixture_data_url("student_a.png")
            img_b = load_fixture_data_url("student_b.png")
            res = enroll_face_images([img_a, img_b], student_id=103, storage_dir=tmpdir)
            self.assertFalse(res.success)
            self.assertIn("match", res.message.lower())


if __name__ == "__main__":
    unittest.main()
