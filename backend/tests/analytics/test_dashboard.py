from datetime import UTC, datetime

from app.analytics.dashboard import render

NOW = datetime(2027, 2, 1, 9, 0, tzinfo=UTC)
EMPTY = {"quality": [], "retention": [], "churn": [], "unprompted": [], "referral": []}


def test_no_pilot():
    assert "No pilot has been created" in render(None, {}, NOW)


def test_empty_pilot_shows_not_yet_instead_of_zero():
    page = render("P", EMPTY, NOW)
    assert page.count('class="big">Not yet') == 4
    assert "Made-up" not in page


def test_values_are_shown_and_name_is_escaped():
    data = dict(EMPTY, retention=[
        {"week_no": 2, "cohort_size": 10, "retained": 6, "retention_pct": 60.0, "status": "OK"}])
    page = render("<b>x", data, NOW)
    assert "6 of 10 first-week riders" in page and "60%" in page
    assert "<b>x" not in page
    assert "Made-up demo data" in render("DEMO", data, NOW)
