import pytest

from iglove import planner
from iglove.ocr import TextBox


def box(text, x, y, w=100, h=24):
    return TextBox(text, x, y, w, h, 1.0)


def test_parse_plan_accepts_allowed_steps_and_rejects_others():
    ok = planner.parse_plan('Here: {"steps": [{"action": "settings_page", "page": "About"}], '
                            '"answer": {"from": "screen", "reads": [{"name": "v", "label": "iOS Version"}], '
                            '"template": "iOS {v}"}}')
    assert ok["steps"][0]["page"] == "About"
    with pytest.raises(planner.PlanFailed, match="allowed"):
        planner.parse_plan('{"steps": [{"action": "tap", "x": 1, "y": 2}], "answer": {"from": "describe"}}')
    with pytest.raises(planner.PlanFailed, match="refused"):
        planner.parse_plan('{"refuse": "it would send a message"}')


def test_read_value_on_the_row_or_below():
    about = [box("iOS Version", 40, 400, 150), box("27.2.1", 450, 402, 80), box("Model Name", 40, 480, 150),
             box("iPhone 17 Pro", 400, 481, 140)]
    assert planner.read_value(about, "iOS Version") == "27.2.1"
    assert planner.read_value([box("Wi-Fi", 40, 300, 80), box("HomeNet", 60, 350, 140)], "Wi-Fi") == "HomeNet"
    assert planner.read_value(about, "Serial Number") is None


def test_fill_needs_every_blank():
    assert planner.fill("iOS {ios_version}", {"ios_version": "27.2.1"}) == "iOS 27.2.1"
    with pytest.raises(planner.PlanFailed):
        planner.fill("iOS {ios_version} on {model}", {"ios_version": "27.2.1"})


def test_symbol_labels_match():
    from iglove import ocr

    assert ocr.find([box("\u00d7", 470, 700, 60)], "\u00d7") and ocr.find([box("=", 470, 1120, 60)], "=")


def test_grounded_answers_only_use_what_is_on_screen():
    screen = [box("iPhone Storage", 160, 110), box("288.23 GB of 512 GB used", 300, 300), box("223.77 GB", 40, 360)]
    assert planner.grounded("288.23 GB of 512 GB is used; 223.77 GB available.", screen)
    assert not planner.grounded("300 GB of 512 GB is used.", screen)
    assert not planner.grounded('The heading is "Example Domain".', screen)
