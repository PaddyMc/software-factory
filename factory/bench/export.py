"""Export SWE-rebench cells as SWE-bench prediction JSONL."""
from __future__ import annotations

import json
from pathlib import Path


VERIFIED = ("solved", "false_pass", "regressed", "tampered")


class ExportError(RuntimeError):
    """A run cannot be exported as SWE-bench predictions."""


def _predictions(run_dir: Path, results: dict, variant: str | None) -> list[dict]:
    cases = results.get("cases", {})
    swe_cells = [cell for cell in results.get("cells", [])
                 if cases.get(cell.get("case"), {}).get("kind") == "swe-rebench"]
    if not swe_cells:
        raise ExportError(f"run {results.get('run', {}).get('id', run_dir.name)} has no swe-rebench cells")

    variant_ids = list(results.get("variants", {}))
    if not variant_ids:
        variant_ids = list(dict.fromkeys(cell.get("variant") for cell in swe_cells))
    if variant is None:
        if len(variant_ids) > 1:
            raise ExportError("run has more than one variant; choose one with --variant ID "
                              f"({', '.join(variant_ids)})")
        variant = variant_ids[0]
    elif variant not in variant_ids:
        raise ExportError(f"unknown variant {variant!r}; choose one of: {', '.join(variant_ids)}")

    selected = [cell for cell in swe_cells if cell.get("variant") == variant]
    if not selected:
        raise ExportError(f"variant {variant!r} has no swe-rebench cells")
    predictions = []
    for case_id, case in cases.items():
        if case.get("kind") != "swe-rebench":
            continue
        first = next((cell for cell in selected
                      if cell.get("case") == case_id and cell.get("repeat") == 1), None)
        patch = ""
        if first is not None and first.get("outcome") in VERIFIED:
            directory = first.get("dir")
            if not directory:
                raise ExportError(f"{case_id}: verified repeat 1 has no cell directory")
            path = Path(directory)
            if not path.is_absolute():
                path = run_dir / path
            path = path / "patch.diff"
            try:
                patch = path.read_text(encoding="utf-8")
            except OSError as e:
                raise ExportError(f"{case_id}: cannot read repeat 1 patch {path}: {e}") from None
        predictions.append({
            "instance_id": case.get("instance", case.get("instance_id", case_id)),
            "model_name_or_path": f"factory-{variant}",
            "model_patch": patch,
        })
    return predictions


def write_predictions(run_dir: Path, results: dict, out: Path, variant: str | None = None) -> int:
    """Write one prediction per SWE-rebench case and return the line count."""
    predictions = _predictions(run_dir, results, variant)
    text = "".join(json.dumps(prediction, ensure_ascii=False) + "\n" for prediction in predictions)
    try:
        Path(out).write_text(text, encoding="utf-8")
    except OSError as e:
        raise ExportError(f"cannot write predictions to {out}: {e}") from None
    return len(predictions)
