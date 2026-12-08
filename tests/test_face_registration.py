import unittest

import cv2
import numpy as np

from src.pipelines.face_pipeline import (
    _classify_capture_pose,
    _classify_profile_pose,
)
from src.pipelines.face_registration import (
    evaluate_face_registration_capture,
    sharpen_face_preview,
)


class FaceRegistrationCaptureTests(unittest.TestCase):
    def _analysis(self, **overrides):
        analysis = {
            "face_count": 1,
            "valid": True,
            "brightness": 130.0,
            "sharpness": 8.0,
            "face_ratio": 0.02,
            "quality_score": 0.9,
            "pose_label": "front",
            "embedding": np.zeros(128, dtype=np.float64),
        }
        analysis.update(overrides)
        return analysis

    def test_detected_left_and_right_are_categorized_independently(self):
        left = evaluate_face_registration_capture(
            self._analysis(pose_label="left")
        )
        right = evaluate_face_registration_capture(
            self._analysis(pose_label="right")
        )

        self.assertEqual(left["category"], "left_profile")
        self.assertEqual(right["category"], "right_profile")
        self.assertTrue(left["accepted"])
        self.assertTrue(right["accepted"])

    def test_profile_landmark_direction_is_not_reversed(self):
        left = _classify_profile_pose(
            jaw_distance_ratio=1.8,
            nose_offset=0.1,
            profile_face_detected=True,
        )
        right = _classify_profile_pose(
            jaw_distance_ratio=1.8,
            nose_offset=-0.1,
            profile_face_detected=True,
        )

        self.assertEqual(left, "left_profile")
        self.assertEqual(right, "right_profile")

    def test_landmark_offset_classifies_front_and_side_without_pose_angles(self):
        self.assertEqual(_classify_capture_pose(1.0, 0.0), "front")
        self.assertEqual(_classify_capture_pose(1.0, 0.1), "left")
        self.assertEqual(_classify_capture_pose(1.0, -0.1), "right")

    def test_dark_blurry_and_unclear_photos_are_rejected(self):
        dark = evaluate_face_registration_capture(
            self._analysis(valid=False, brightness=20.0)
        )
        blurry = evaluate_face_registration_capture(
            self._analysis(valid=False, sharpness=1.0)
        )
        unclear = evaluate_face_registration_capture(
            self._analysis(pose_label="unclear")
        )

        self.assertFalse(dark["accepted"])
        self.assertIn("too dark", dark["message"])
        self.assertFalse(blurry["accepted"])
        self.assertIn("blurry", blurry["message"])
        self.assertFalse(unclear["accepted"])
        self.assertIn("orientation", unclear["message"])

    def test_multiple_faces_are_rejected(self):
        result = evaluate_face_registration_capture(
            self._analysis(face_count=2)
        )

        self.assertFalse(result["accepted"])
        self.assertIn("More than one face", result["message"])

    def test_face_that_is_too_small_is_rejected(self):
        result = evaluate_face_registration_capture(
            self._analysis(valid=False, face_ratio=0.003)
        )

        self.assertFalse(result["accepted"])
        self.assertIn("Move closer", result["message"])

    def test_local_sharpening_is_preview_only_and_does_not_mutate_input(self):
        image = np.zeros((32, 32, 3), dtype=np.uint8)
        image[:, 16:] = 255
        blurred = cv2.GaussianBlur(image, (0, 0), sigmaX=2.0)
        original = blurred.copy()

        sharpened = sharpen_face_preview(blurred)

        self.assertEqual(sharpened.shape, blurred.shape)
        self.assertEqual(sharpened.dtype, np.uint8)
        self.assertFalse(np.array_equal(sharpened, blurred))
        np.testing.assert_array_equal(blurred, original)

    def test_first_accepted_photo_anchors_identity_check(self):
        result = evaluate_face_registration_capture(self._analysis())

        self.assertTrue(result["accepted"])
        self.assertFalse(result["identity_checked"])
        self.assertEqual(result["category"], "front")
        self.assertEqual(result["quality_score"], 0.9)

    def test_other_views_must_match_an_existing_face_embedding(self):
        matching_embedding = np.zeros(128)
        matching_embedding[0] = 0.1
        mismatching_embedding = np.zeros(128)
        mismatching_embedding[0] = 0.5
        matching = evaluate_face_registration_capture(
            self._analysis(embedding=matching_embedding),
            [np.zeros(128)],
        )
        mismatching = evaluate_face_registration_capture(
            self._analysis(embedding=mismatching_embedding),
            [np.zeros(128)],
        )

        self.assertTrue(matching["accepted"])
        self.assertTrue(matching["identity_checked"])
        self.assertFalse(mismatching["accepted"])
        self.assertIn("does not match", mismatching["message"])

    def test_invalid_saved_embeddings_fail_explicitly(self):
        result = evaluate_face_registration_capture(
            self._analysis(),
            [[float("nan")] * 128],
        )

        self.assertFalse(result["accepted"])
        self.assertIn("saved face templates", result["message"])


if __name__ == "__main__":
    unittest.main()
