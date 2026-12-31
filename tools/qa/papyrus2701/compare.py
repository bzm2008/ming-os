"""Summarize observed startup and first editing costs from paired GTK processes."""
import json
from pathlib import Path
import sys
import statistics

OUT = Path(sys.argv[1])
pairs = (("normal", "search"), ("normal", "new"), ("normal", "ai"),
         ("compact", "search"), ("large-text", "search"))
result = {"passed": False, "pairs": {}}
for view, case in pairs:
    reports = []
    for side in ("baseline", "candidate"):
        path = OUT / (view + "-" + case + "-" + side + ".json")
        data = json.loads(path.read_text())
        assert data["passed"] and (data["source_side"], data["view"], data["case"]) == (side, view, case)
        reports.append(data)
    baseline, candidate = reports
    assert baseline["home_editor_constructed"] and not candidate["home_editor_constructed"]
    assert candidate["home_widget_count"] < baseline["home_widget_count"]
    for section in ("home_geometry", "editor_geometry"):
        assert baseline[section] == candidate[section], ("geometry drift", view, case, section)
    values = {"home_widget_count_delta": candidate["home_widget_count"] - baseline["home_widget_count"],
              "home_frame_same_pixels": baseline["home_frame_sha256"] == candidate["home_frame_sha256"],
              "editor_frame_same_pixels": baseline["editor_frame_sha256"] == candidate["editor_frame_sha256"]}
    assert values["home_frame_same_pixels"] and values["editor_frame_same_pixels"], (view, case, values)
    for name in ("construct_ms", "first_draw_ms", "first_editor_visible_ms"):
        values[name] = {"baseline": baseline[name], "candidate": candidate[name],
                        "delta": round(candidate[name] - baseline[name], 3)}
    for phase in ("home_memory", "editor_memory", "home_after_memory"):
        values[phase] = {key: {"baseline": baseline[phase][key], "candidate": candidate[phase][key],
                              "delta": candidate[phase][key] - baseline[phase][key]}
                         for key in ("pss_kib", "uss_kib", "rss_kib")}
    result["pairs"][view + "-" + case] = values
normal = [result["pairs"]["normal-" + case] for case in ("search", "new", "ai")]
result["normal_median_home_pss_delta_kib"] = sorted(row["home_memory"]["pss_kib"]["delta"] for row in normal)[1]
result["normal_median_home_uss_delta_kib"] = sorted(row["home_memory"]["uss_kib"]["delta"] for row in normal)[1]
result["scope"] = "source-level GTK3 under Xvfb, same 2 GiB container; not installed VM or physical hardware"
result["repeated_search"] = {}
for view in ("normal", "large-text"):
    rows = []
    for suffix in [""] + ["repeat-%d-" % i for i in range(1, 7)]:
        pair = [json.loads((OUT / (suffix + view + "-search-" + side + ".json")).read_bytes())
                for side in ("baseline", "candidate")]
        a, b = pair
        assert a["passed"] and b["passed"] and a["home_widget_count"] > b["home_widget_count"]
        assert all(a[k] == b[k] for k in ("home_geometry", "editor_geometry", "home_frame_sha256"))
        rows.append([dict(draw=item["first_draw_ms"], editor=item["first_editor_visible_ms"],
                          pss=item["home_memory"]["pss_kib"], uss=item["home_memory"]["uss_kib"])
                     for item in pair])
    result["repeated_search"][view] = {
        "pairs": rows, "median_delta": {k: round(statistics.median(b[k]-a[k] for a, b in rows), 3)
                                        for k in ("draw", "editor", "pss", "uss")}}
result["passed"] = True
(OUT / "paired.json").write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result, indent=2))
