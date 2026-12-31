import sys
from pathlib import Path
from unittest.mock import Mock, MagicMock
import cv2
import numpy as np
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parent))
import fetch


def test_image_pair_uses_puzzle_library_and_css_distance(monkeypatch):
    rng=np.random.default_rng(15)
    background=cv2.GaussianBlur(rng.integers(30,220,(150,300,3),dtype=np.uint8),(3,3),0)
    piece=background[50:100,175:225].copy()
    images=[cv2.imencode('.png',im)[1].tobytes() for im in (background,piece)]
    page=MagicMock();page.frames=[]
    page.evaluate.return_value={'hasCanvas':True,'canvasRect':{'x':0,'y':0,'width':300,'height':150},
        'pieceRect':{'x':0,'y':50,'width':50,'height':50},
        'handleRect':{'x':0,'y':200,'width':20,'height':20},
        'trackRect':{'x':0,'y':200,'width':260,'height':20}}
    page.locator.return_value.first.screenshot.side_effect=images
    monkeypatch.setattr(fetch,'slider_viewport_geometry',lambda ctx:ctx.evaluate.return_value)
    page.content.return_value='fixture passed'+'x'*200001
    drag=Mock(return_value=3000);monkeypatch.setattr(fetch,'drag_slider',drag)
    detector=Mock()
    result=fetch.solve_datadome_captcha(page,detector,max_attempts=1)
    assert result['solved'] and result['mode']=='puzzlecaptcha_opencv'
    assert drag.call_args.kwargs['distance_x']==pytest.approx(168)
    detector.detect_from_bytes.assert_not_called()


def test_plain_slider_does_not_call_image_detector(monkeypatch):
    page=MagicMock();page.frames=[]
    page.evaluate.return_value={'hasCanvas':False,
        'handleRect':{'x':0,'y':200,'width':20,'height':20},
        'trackRect':{'x':0,'y':200,'width':260,'height':20},
        'targetRect':{'x':240,'y':200,'width':20,'height':20}}
    monkeypatch.setattr(fetch,'slider_viewport_geometry',lambda ctx:ctx.evaluate.return_value)
    page.content.return_value='fixture passed'+'x'*200001
    monkeypatch.setattr(fetch,'drag_slider',Mock(return_value=3000))
    detector=Mock()
    result=fetch.solve_datadome_captcha(page,detector,max_attempts=1)
    assert result['mode']=='target'
    detector.detect_from_bytes.assert_not_called()


def test_hard_block_stops_outer_solver_loop(monkeypatch):
    page=MagicMock();page.content.return_value='captcha-delivery.com/captcha/ You have been blocked'
    solve=Mock(return_value={'solved':False,'reason':'hard_blocked_by_datadome'})
    monkeypatch.setattr(fetch,'solve_datadome_captcha',solve)
    monkeypatch.setattr(fetch,'is_slider_captcha_challenge',Mock(return_value=True))
    _,metadata=fetch.settle_or_solve(page,Mock(),retries=10)
    assert metadata['reason']=='hard_blocked_by_datadome'
    solve.assert_called_once()


def test_viewport_geometry_uses_element_boxes_without_manual_iframe_offset():
    ctx=MagicMock()
    boxes={
        'data-allegro-slider-handle':{'x':120,'y':175,'width':30,'height':30},
        'data-allegro-slider-track':{'x':120,'y':175,'width':250,'height':30},
        'data-allegro-slider-target':{'x':340,'y':175,'width':30,'height':30},
    }
    def locator(selector):
        attribute=selector.split('[')[1].split('=')[0]
        loc=MagicMock()
        loc.first.count.return_value=int(attribute in boxes)
        loc.first.bounding_box.return_value=boxes.get(attribute)
        return loc
    ctx.locator.side_effect=locator
    geometry=fetch.slider_viewport_geometry(ctx)
    assert geometry['handleRect']==boxes['data-allegro-slider-handle']
    assert geometry['handleRect']['y']+geometry['handleRect']['height']/2==190
    assert geometry['canvasRect'] is None


@pytest.mark.parametrize('target_x',[100,240,320])
def test_drag_parameters_follow_current_target_geometry(monkeypatch,target_x):
    page=MagicMock();page.frames=[]
    page.evaluate.return_value={'hasCanvas':False}
    geometry={'handleRect':{'x':0,'y':200,'width':20,'height':20},
              'targetRect':{'x':target_x,'y':220,'width':20,'height':20}}
    monkeypatch.setattr(fetch,'slider_viewport_geometry',lambda ctx:geometry)
    page.content.return_value='fixture passed'+'x'*200001
    drag=Mock(return_value=1000);monkeypatch.setattr(fetch,'drag_slider',drag)
    result=fetch.solve_datadome_captcha(page,Mock(),max_attempts=1)
    assert result['solved']
    assert drag.call_args.kwargs['distance_x']==target_x
    assert drag.call_args.kwargs['distance_y']==20
    assert drag.call_args.kwargs['hold_delay_ms']==0


def test_missing_target_does_not_guess_a_fixed_drag_distance(monkeypatch):
    page=MagicMock();page.frames=[]
    page.evaluate.return_value={'hasCanvas':False}
    monkeypatch.setattr(fetch,'slider_viewport_geometry',lambda ctx:{'handleRect':{'x':0,'y':200,'width':20,'height':20}})
    drag=Mock();monkeypatch.setattr(fetch,'drag_slider',drag)
    result=fetch.solve_datadome_captcha(page,Mock(),max_attempts=1)
    assert result['solved'] is False
    drag.assert_not_called()
