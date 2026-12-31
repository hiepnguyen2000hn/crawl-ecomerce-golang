import cv2
import numpy as np
import pytest

from puzzle_solver import PuzzleSolver, PuzzleMatchError, PuzzleMatch, drag_distance


def png(image):
    return cv2.imencode('.png', image)[1].tobytes()


def sample(seed=15, x=175):
    rng = np.random.default_rng(seed)
    background = cv2.GaussianBlur(rng.integers(30,220,(150,300,3),dtype=np.uint8),(3,3),0)
    piece = background[50:100,x:x+50].copy()
    return background,piece


@pytest.mark.parametrize('x',[90,130,175,220])
def test_matches_known_image_location(x):
    background,piece=sample(x=x)
    result=PuzzleSolver().match(png(background),png(piece))
    assert result.x==x and result.y==50
    assert result.confidence>=0.55
    assert result.method=='puzzlecaptcha_opencv'


def test_transparent_padding_preserves_offset():
    background,piece=sample()
    padded=np.zeros((70,70,4),dtype=np.uint8)
    padded[10:60,12:62,:3]=piece
    padded[10:60,12:62,3]=255
    result=PuzzleSolver().match(png(background),png(padded))
    assert result.x==175 and result.crop_x==12 and result.crop_y==10


def test_white_piece_is_not_a_valid_puzzle():
    background,_=sample()
    with pytest.raises(PuzzleMatchError):
        PuzzleSolver().match(png(background),png(np.full((50,50,3),255,dtype=np.uint8)))


def test_unrelated_images_are_rejected():
    background,piece=sample()
    other,_=sample(seed=140)
    with pytest.raises(PuzzleMatchError,match='confidence'):
        PuzzleSolver().match(png(other),png(piece))


def test_piece_larger_than_background_is_rejected():
    background,piece=sample()
    with pytest.raises(PuzzleMatchError,match='larger'):
        PuzzleSolver().match(png(piece),png(background))


def test_search_excludes_initial_piece_self_match():
    background,piece=sample()
    background[50:100,0:50]=piece
    result=PuzzleSolver().match(png(background),png(piece),search_start_x=60)
    assert result.x==175


def test_css_drag_accounts_for_padding_and_travel_ratio():
    result=PuzzleMatch(175,50,50,50,10,0,0.9)
    delta=drag_distance(result,{'x':20,'width':300},{'x':20},
                        {'width':260},{'width':20})
    assert delta==pytest.approx(158.4)


def test_zero_distance_is_not_dragged():
    with pytest.raises(PuzzleMatchError):
        drag_distance(PuzzleMatch(0,0,50,50,0,0,0.9),{'x':0,'width':300},{'x':0})
