"""Validated byte-image adapter for vsmutok/PuzzleCaptchaSolver (OpenCV)."""
from dataclasses import dataclass
from pathlib import Path
import tempfile

import cv2
import numpy as np

from vendor.puzzlecaptcha import PuzzleCaptchaSolver


class PuzzleMatchError(ValueError):
    pass


@dataclass(frozen=True)
class PuzzleMatch:
    x: float
    y: float
    width: int
    height: int
    crop_x: int
    crop_y: int
    confidence: float
    method: str = 'puzzlecaptcha_opencv'


def decode_image(data):
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None:
        raise PuzzleMatchError('Invalid puzzle image')
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    return image


def crop_piece(image):
    if image.ndim == 3 and image.shape[2] == 4:
        mask = (image[:, :, 3] > 0).astype(np.uint8)
        image = image[:, :, :3]
    else:
        # Element screenshots commonly have a white surround instead of alpha.
        mask = (cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) < 245).astype(np.uint8)
    points = cv2.findNonZero(mask)
    if points is None:
        raise PuzzleMatchError('Puzzle piece is empty')
    x, y, width, height = cv2.boundingRect(points)
    if width < 8 or height < 8:
        raise PuzzleMatchError('Puzzle piece is too small')
    return image[y:y+height, x:x+width], x, y


class PuzzleSolver:
    def __init__(self, min_confidence=0.55):
        self.min_confidence = min_confidence

    def match(self, background_bytes, piece_bytes, *, output_path=None, search_start_x=0):
        background = decode_image(background_bytes)
        if background.shape[2] == 4:
            background = background[:, :, :3]
        piece, crop_x, crop_y = crop_piece(decode_image(piece_bytes))
        height, width = piece.shape[:2]
        if width > background.shape[1] or height > background.shape[0]:
            raise PuzzleMatchError('Puzzle piece is larger than background')
        search_start_x = max(0, int(search_start_x))
        if search_start_x + width > background.shape[1]:
            raise PuzzleMatchError('No puzzle search area remains')
        background = background[:, search_start_x:]
        # Call the vendored library for edge processing and final position.
        with tempfile.TemporaryDirectory(prefix='allegro-puzzle-') as temp_dir:
            result_file = output_path or str(Path(temp_dir)/'match.png')
            upstream = PuzzleCaptchaSolver(None, None, str(result_file))
            piece_edges = upstream.apply_edge_detection(piece)
            background_edges = upstream.apply_edge_detection(background)
            if np.count_nonzero(piece_edges) < 12:
                raise PuzzleMatchError('Puzzle piece has insufficient edges')
            scores = cv2.matchTemplate(background_edges, piece_edges, cv2.TM_CCOEFF_NORMED)
            scores = np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)
            _, confidence, _, location = cv2.minMaxLoc(scores)
            if confidence < self.min_confidence:
                raise PuzzleMatchError(f'Puzzle match confidence too low ({confidence:.3f})')
            x = upstream.find_position_of_slide(piece_edges, background_edges)
        return PuzzleMatch(float(x + search_start_x), float(location[1]), width, height, crop_x, crop_y, float(confidence))


def drag_distance(match, background_rect, piece_rect, track_rect=None, handle_rect=None):
    # Images are captured at CSS scale, so matching coordinates are CSS pixels.
    delta = background_rect['x'] + match.x - (piece_rect['x'] + match.crop_x)
    if track_rect and handle_rect:
        image_travel = background_rect['width'] - match.width
        slider_travel = track_rect['width'] - handle_rect['width']
        if image_travel <= 0 or slider_travel <= 0:
            raise PuzzleMatchError('Invalid puzzle/slider travel')
        delta *= slider_travel / image_travel
    if not np.isfinite(delta) or delta <= 1:
        raise PuzzleMatchError('Puzzle has no positive drag distance')
    return float(delta)
