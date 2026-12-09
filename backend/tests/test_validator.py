from app.validator import Baseline, validate_rows
from tests.conftest import good_row

D = "2026-12-10"


def run(rows, **kw):
    return validate_rows(rows, "DEL", "BOM", D, **kw)


def test_accepts_good_and_normalises():
    r = run([good_row(flight="6E 2145")])
    assert len(r.accepted) == 1 and r.accepted[0]["flight_no"] == "6E2145"


def test_rejections_have_reasons():
    rows = [
        good_row(fare=300),                       # below floor
        good_row(fare=900000),                    # above ceiling
        good_row(flight="ZZZ9"),                  # bad flight number
        good_row(dep="06:00", arr="06:00"),       # same times
        good_row(dep="06:00", arr="06:10"),       # 10 min flight
        good_row(dep="25:00"),                    # bad time
        good_row(origin="BOM", dest="DEL"),       # wrong route
        good_row(d="2026-12-11"),                 # wrong date
        good_row(source="Evil Corp"),             # unknown source
        {"Source": "IndiGo"},                     # missing keys
        "garbage",
    ]
    r = run(rows)
    assert not r.accepted and len(r.rejected) == len(rows)
    assert r.suspicious


def test_overnight_flight_ok_and_placeholder_flight_ok():
    assert len(run([good_row(dep="23:30", arr="01:45")]).accepted) == 1
    assert len(run([good_row(flight="FLIGHT")]).accepted) == 1


def test_duplicates_removed():
    r = run([good_row(), good_row()])
    assert len(r.accepted) == 1 and r.reasons() == {"duplicate": 1}


def test_outlier_vs_baseline_only_with_enough_samples():
    rows = [good_row(fare=20000), good_row(fare=1200, flight="6E100")]
    assert len(run(rows, baseline=Baseline(4000, 5)).accepted) == 2        # too little history: not applied
    r = run(rows, baseline=Baseline(4000, 50))
    assert not r.accepted and all("outlier" in x["reason"] for x in r.rejected)


def test_any_source_allowed_for_api():
    assert len(run([good_row(source="Amadeus")], allowed_sources=None).accepted) == 1
