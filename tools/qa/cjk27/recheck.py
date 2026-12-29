"""Re-register the first two archived Xvfb matrices, without changing original evidence."""
import hashlib
import json
from pathlib import Path
import sys

from PIL import Image

import metrics


def move(box, offset):
    return [box[0] + offset[0], box[1] + offset[1], *box[2:]]


def main(source, destination):
    manifest = (source / "SHA256SUMS").read_bytes()
    checksums = {line[66:]: line[:64] for line in manifest.decode().splitlines()}

    def verified(path):
        if hashlib.sha256(path.read_bytes()).hexdigest() != checksums[str(path.relative_to(source))]:
            raise ValueError(f"changed archived input {path.name}")
        return path

    original = json.loads(verified(source / "summary.json").read_text())
    if original["problems"] or len(original["cases"]) != 32:
        raise ValueError("expected the complete C04 comparison")
    corrections = {}
    rows = {}
    for tag in original["cases"]:
        folder = source / tag
        record = json.loads(verified(folder / "evidence.json").read_text())
        if "native_transform" in record or len(record["labels"]) != 4:
            raise ValueError("requires original legacy pixel coordinates")
        rows[tag] = record
        page = Image.open(verified(folder / "page.png")).convert("RGB")
        hidden = Image.open(verified(folder / "text-hidden.png")).convert("RGB")
        for label in record["labels"]:
            x, y, w, h = label["ink"]
            actual = metrics.raster_bounds(page, hidden, [x - 10, y - 10, w + 20, h + 20])
            corrections.setdefault(tag.split("-")[2], []).append((label["ink"], actual))

    offsets = {key: metrics.infer_offset(items) for key, items in corrections.items()}
    destination.mkdir(mode=0o700, exist_ok=False)
    for tag, record in rows.items():
        folder = source / tag
        page = Image.open(verified(folder / "page.png")).convert("RGB")
        hidden = Image.open(verified(folder / "text-hidden.png")).convert("RGB")
        offset = offsets[tag.split("-")[2]]
        record["inferred_pixel_offset"] = offset
        record["viewport"] = move(record["viewport"], offset)
        output = destination / tag
        output.mkdir()
        for i, label in enumerate(record["labels"]):
            for field in ("allocation", "ink", "logical", "layout_origin"):
                label[field] = move(label[field], offset)
            label["raster"] = metrics.raster_bounds(page, hidden, label["allocation"])
            for cell in label["cells"]:
                cell["box"] = move(cell["box"], offset)
                cell.update(metrics.ink_samples(page, hidden, cell["box"]))
            errors = metrics.violations(label, record["viewport"])
            if errors:
                raise ValueError((tag, label["text"], errors))
            metrics.save_zoom(page, label["allocation"], output / f"zoom-{i}.png")
        (output / "aligned.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    summary = {"input_manifest_sha256": hashlib.sha256(manifest).hexdigest(), "source": original["source"],
               "inferred_pixel_offsets": offsets, "aligned_cases": len(rows),
               "scope": "Offline pixel alignment only. No repeat application execution."}
    (destination / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(summary)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
