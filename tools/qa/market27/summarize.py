"""Compare real scale evidence without confusing a configured setting with larger text."""
import json
from pathlib import Path
import statistics
import sys


def check_contrast(case, expected):
    wps = case.get("details", {}).get("wps", {})
    if wps.get("high_contrast_active") is not expected:
        return False
    if wps.get("focus_checks") != ["兼容助手", "获取 WPS"]:
        return False
    for key in ("detail_labels", "dark_labels"):
        rows = [row for row in wps.get(key, []) if "ink_contrast" in row]
        if len(rows) != 4 or any(not 4.5 <= row["ink_contrast"].get("ratio", 0) <= 21 for row in rows):
            return False
        if not any("隔离风险" in row["text"] for row in rows):
            return False
    return True


def summarize(root):
    data = {}
    errors = []
    for tag in ("1366x768-100", "1920x1080-200"):
        try:
            data[tag] = json.loads((root / tag / "result.json").read_text())
        except (OSError, ValueError) as exc:
            errors.append(f"{tag}: {exc}")
    report = {
        "functional_checks_passed": False, "scenario_errors": errors,
        "text_scale_comparison": {}, "layout_observations": [],
        "scope": "source GTK lab; no real publisher install or website access",
    }
    report["cases"] = {
        tag: {key: case.get(key) for key in (
            "functional_checks_passed", "window_px", "device_pixel_scale", "requested_text_percent",
            "text_setting_readback", "gtk_xft_dpi", "errors")}
        for tag, case in data.items()
    }
    contrast = root.name == "high-contrast"
    report["high_contrast_requested"] = contrast
    for tag, case in data.items():
        report["cases"][tag]["contrast_verified"] = check_contrast(case, contrast)
        if not report["cases"][tag]["contrast_verified"]:
            report["layout_observations"].append({
                "case": tag, "control": "WPS detail", "finding": "contrast, focus or actual preference unverified",
            })
        timings = [row["render_time_ms_including_debounce"] for row in case["queries"].values()]
        if timings:
            report["cases"][tag]["search_ms"] = {
                "count": len(timings), "median": statistics.median(timings), "max": max(timings)}
        samples = []
        for query, row in case["queries"].items():
            for app, metrics in row["target_labels"].items():
                samples.extend((f"search:{query}:{app}", value) for value in metrics)
        for category, row in case["categories"].items():
            samples.extend((f"category:{category}", value) for value in row["target_labels"])
        for app, row in case["details"].items():
            samples.extend((f"detail:{app}", value) for value in row["detail_labels"])
        for context, label in samples:
            x, _, width, _ = label["bounds"]
            left, _, viewport_width, _ = label["viewport_bounds"]
            for finding, present in (
                ("ellipsized label", label["ellipsized"]),
                ("label allocation outside horizontal viewport",
                 x < left - 1 or x + width > left + viewport_width + 1),
                ("unknown glyph", bool(label["unknown_glyphs"])),
            ):
                if present:
                    report["layout_observations"].append({
                        "case": tag, "control": context, "text": label["text"], "finding": finding,
                    })
    # Compare identical real labels across the two screen cases. This measures
    # the effective Pango font size instead of relying solely on gsettings.
    if len(data) == 2:
        normal, large = (data[tag] for tag in ("1366x768-100", "1920x1080-200"))
        for query, app in (("UU", "uuyc"), ("WPS", "wps"), ("WorkBuddy", "workbuddy")):
            left = normal["queries"].get(query, {}).get("target_labels", {}).get(app, [])
            right = large["queries"].get(query, {}).get("target_labels", {}).get(app, [])
            by_text = {value["text"]: value for value in right}
            for before in left:
                after = by_text.get(before["text"])
                if not after:
                    continue
                first = before["font_px_at_96dpi"]
                second = after["font_px_at_96dpi"]
                ratio = round(max(second) / max(first), 3) if first and second and max(first) else None
                height_before, height_after = before["logical_text_px"][1], after["logical_text_px"][1]
                height_ratio = round(height_after / height_before, 3) if height_before else None
                record = {
                    "font_px_100": first, "font_px_200": second, "measured_ratio": ratio,
                    "actual_line_height_ratio": height_ratio,
                    "actual_font_doubled": (before["line_count"] == after["line_count"] == 1
                                            and height_ratio is not None and 1.75 <= height_ratio <= 2.25),
                    "ellipsized_100": before["ellipsized"], "ellipsized_200": after["ellipsized"],
                }
                report["text_scale_comparison"][app + " · " + before["text"]] = record
    comparisons = report["text_scale_comparison"]
    report["effective_200_percent_text_verified"] = bool(
        comparisons and all(value["actual_font_doubled"] for value in comparisons.values()))
    report["functional_checks_passed"] = (
        len(data) == 2 and not errors
        and all(case["functional_checks_passed"] for case in data.values()))
    if not report["effective_200_percent_text_verified"]:
        report["layout_observations"].append({
            "finding": "200% requested; effective doubling of real catalog labels did not verify",
        })
    (root / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return (report["functional_checks_passed"] and report["effective_200_percent_text_verified"]
            and not report["layout_observations"])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: summarize.py /proof")
    raise SystemExit(0 if summarize(Path(sys.argv[1])) else 1)
