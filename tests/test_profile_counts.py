from __future__ import annotations

import json
from pathlib import Path

from seams.profile import profile_json_dir


def test_value_counts_record_occurrences(tmp_path: Path) -> None:
    docs = [{"_id": i, "k": "a"} for i in range(3)] + [{"_id": 9, "k": "b"}]
    (tmp_path / "c.json").write_text(json.dumps(docs))
    (cp,) = profile_json_dir(tmp_path)
    k = next(f for f in cp.fields if f.path == "k")
    assert dict(zip(k.values, k.value_counts)) == {"a": 3, "b": 1}
