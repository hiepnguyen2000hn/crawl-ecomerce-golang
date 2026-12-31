import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

spec=importlib.util.spec_from_file_location('allegro_diag',Path(__file__).with_name('allegro_datadome_diagnostic.py'))
diag=importlib.util.module_from_spec(spec);spec.loader.exec_module(diag)


def test_replay_maps_recorded_offsets_and_preserves_time(monkeypatch):
    clock=SimpleNamespace(now=0.0)
    monkeypatch.setattr(diag.time,'perf_counter',lambda:clock.now)
    page=Mock();page.wait_for_timeout.side_effect=lambda ms:setattr(clock,'now',clock.now+ms/1000)
    trace={'down':{'x':100,'y':20,'at':1000},'up':{'x':300,'y':30,'at':2600},
           'dx':200,'duration_ms':1600,'points':[{'x':150,'y':23,'at':1400},{'x':290,'y':29,'at':2500}]}
    elapsed=diag.replay_pointer_trace(page,trace,10,40,100)
    assert elapsed==pytest.approx(1600)
    assert [c.args for c in page.mouse.move.call_args_list]==[(10,40),(35,43),(105,49),(110,50)]
    page.mouse.down.assert_called_once();page.mouse.up.assert_called_once()


def test_replay_releases_mouse_when_page_closes(monkeypatch):
    page=Mock();page.mouse.move.side_effect=[None,RuntimeError('closed')]
    trace={'down':{'x':0,'y':0,'at':0},'up':{'x':200,'y':10,'at':1600},
           'dx':200,'duration_ms':1600,'points':[{'x':50,'y':2,'at':200}]}
    with pytest.raises(RuntimeError):diag.replay_pointer_trace(page,trace,10,40,100)
    page.mouse.up.assert_called_once()
