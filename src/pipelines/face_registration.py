import cv2
import numpy as np

from src.pipelines.face_matching import evaluate_face_match_details


REGISTRATION_POSES = ("front", "left_profile", "right_profile")
POSE_LABELS = {
    "front": "front",
    "left": "left_profile",
    "left_profile": "left_profile",
    "right": "right_profile",
    "right_profile": "right_profile",
}
POSE_MESSAGES = {
    "front": "Front view detected.",
    "left_profile": "Left profile detected.",
    "right_profile": "Right profile detected.",
}


def sharpen_face_preview(image):
    image = np.asarray(image)
    if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8:
        raise ValueError("Expected an 8-bit RGB image.")
    blurred = cv2.GaussianBlur(image, (0, 0), sigmaX=1.0)
    return cv2.addWeighted(image, 1.25, blurred, -0.25, 0)


def evaluate_face_registration_capture(analysis, reference_embeddings=()):
    if not isinstance(analysis, dict):
        return _rejected("Could not process image. Please take another photo.")

    face_count = analysis.get("face_count", 0)
    if face_count == 0:
        return _rejected("No face detected. Please retake the photo.")
    if face_count != 1:
        return _rejected(
            "More than one face detected. Make sure only one person is in the photo."
        )

    if not analysis.get("valid", False):
        brightness = analysis.get("brightness", 0.0)
        sharpness = analysis.get("sharpness", 0.0)
        face_ratio = analysis.get("face_ratio", 0.0)
        if brightness < 30:
            message = "Image quality poor — the photo is too dark. Please retake it."
        elif sharpness < 2.0:
            message = "Image quality poor — the photo is blurry. Please retake it."
        elif face_ratio < 0.005:
            message = "Face not visible enough. Move closer and retake the photo."
        else:
            message = "Image quality poor. Please retake the photo."
        return _rejected(message)

    category = POSE_LABELS.get(analysis.get("pose_label"))
    if category is None:
        return _rejected(
            "Unable to identify face orientation. Please take another photo."
        )

    try:
        embedding = np.asarray(analysis.get("embedding"), dtype=np.float64)
    except (TypeError, ValueError):
        return _rejected("Could not verify this face. Please take another photo.")
    if embedding.ndim != 1 or not np.isfinite(embedding).all():
        return _rejected("Could not verify this face. Please take another photo.")

    references = []
    try:
        for reference in reference_embeddings:
            reference = np.asarray(reference, dtype=np.float64)
            if reference.ndim != 1 or not np.isfinite(reference).all():
                return _rejected(
                    "Could not verify the saved face templates. Please refresh and try again."
                )
            references.append(reference)
    except (TypeError, ValueError):
        return _rejected(
            "Could not verify the saved face templates. Please refresh and try again."
        )

    if references:
        try:
            reference_matrix = np.vstack(references)
        except ValueError:
            return _rejected(
                "Could not verify the saved face templates. Please refresh and try again."
            )
        student_id, distance, _, _, _, _ = evaluate_face_match_details(
            embedding,
            {
                "embeddings": reference_matrix,
                "student_ids": [1] * len(references),
            },
            candidate_student_ids=[1],
        )
        if student_id is None or distance is None:
            return _rejected(
                "This face does not match the previous photo. Please retake it."
            )

    return {
        "accepted": True,
        "category": category,
        "message": POSE_MESSAGES[category],
        "embedding": embedding,
        "identity_checked": bool(references),
        "quality_score": analysis.get("quality_score"),
    }


def _rejected(message):
    return {
        "accepted": False,
        "category": None,
        "message": message,
        "embedding": None,
        "identity_checked": False,
        "quality_score": None,
    }
