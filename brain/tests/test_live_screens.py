import types

from palantiri.grammar import parse_line
from palantiri.server.session import Display, Session


def two_screens():
    s = Session.__new__(Session)
    s.displays = {1: Display(1, 1470, 956, 2, (0, 0)), 2: Display(2, 1920, 1080, 1, (-279, -1080))}
    s.primary = s.displays[1]
    s.state = {"pointer": [100, 100]}
    s.mode = "action"
    frame = types.SimpleNamespace(width=1931, height=2048, meta={"region": [-279, -1080, 1920, 2036]})
    return s, frame


def test_live_looks_at_the_front_windows_screen():
    s, f = two_screens()
    s.state["front_window"] = [-200, -1000, 1200, 800]
    assert s.live_view(f) == (0, 0, 1931, 1086)
    s.state["front_window"] = [100, 50, 1000, 700]
    assert s.live_view(f) == (281, 1086, 1478, 962)


def test_look_pins_another_screen():
    s, f = two_screens()
    s.pin_live_screen(2)
    assert s.live_view(f) == (0, 0, 1931, 1086)


def test_one_screen_shows_everything():
    s, f = two_screens()
    s.displays = {1: s.primary}
    assert s.live_view(f) is None


def test_clicks_map_back_from_one_screen():
    cmd = parse_line("click 100 100", 1931, 2048, seen=(1181, 768), view=(281, 1086, 1478, 962))
    assert cmd.raw == "click 406 1211"


def test_clicks_snap_to_the_element_they_hit_or_nearly_hit():
    from palantiri.server.session import snap_click

    t = types.SimpleNamespace(width=1931, height=2048, elements=[
        {"n": 1, "role": "AXLink", "x": 1300, "y": 1300, "w": 200, "h": 120},
        {"n": 2, "role": "AXButton", "x": 1340, "y": 1340, "w": 40, "h": 30},
        {"n": 3, "role": "AXGroup", "x": 0, "y": 0, "w": 1931, "h": 2048},
        {"n": 4, "role": "AXButton", "x": 10, "y": 10, "w": 40, "h": 30, "enabled": False}])
    assert snap_click(1356, 1357, t) == (1360, 1355)       # inside the small button: its centre
    assert snap_click(1290, 1290, t) == (1400, 1360)       # just outside the link: pulled in
    assert snap_click(600, 600, t) is None                 # empty page: left alone
    assert snap_click(20, 20, t) is None                   # disabled: never a target


def test_a_missed_click_is_retried_at_the_nearest_real_target():
    from palantiri.server.session import _NO_EFFECT, retry_target

    t = types.SimpleNamespace(width=1931, height=2048, elements=[
        {"n": 1, "role": "AXLink", "x": 1300, "y": 1300, "w": 200, "h": 120},
        {"n": 2, "role": "AXButton", "x": 1600, "y": 1330, "w": 40, "h": 30}])
    assert retry_target(1250, 1350, t) == (1400, 1360)     # beside the link: its centre
    assert retry_target(100, 100, t) is None               # nothing nearby: no blind retry
    assert _NO_EFFECT.match("click 10 20 (error: no_effect: nothing on screen changed)")
    assert not _NO_EFFECT.match("click 10 20 (ok)")
