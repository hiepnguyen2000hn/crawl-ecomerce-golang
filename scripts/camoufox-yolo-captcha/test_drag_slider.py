from types import SimpleNamespace
from unittest.mock import Mock
import pytest
import captcha_solver as solver


def fake_page(monkeypatch):
    clock=SimpleNamespace(now=0.0)
    monkeypatch.setattr(solver.time,'perf_counter',lambda:clock.now)
    page=Mock()
    page.wait_for_timeout.side_effect=lambda ms:setattr(clock,'now',clock.now+ms/1000)
    return page,clock


def test_drag_releases_mouse_on_motion_error(monkeypatch):
    page,_=fake_page(monkeypatch)
    page.mouse.move.side_effect=[None,RuntimeError('closed')]
    with pytest.raises(RuntimeError):
        solver.drag_slider(page,10,20,200)
    page.mouse.up.assert_called_once()


def test_default_drag_preserves_existing_behavior(monkeypatch):
    page,_=fake_page(monkeypatch)
    solver.drag_slider(page,10,20,200,overshoot_px=2)
    assert [call.args for call in page.mouse.move.call_args_list]==[(10,20),(212,20.0),(210,20.0)]
