"""Compare ordinary Markdown with a same-input search on this machine."""

import json
import statistics
import sys
import timeit
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "src"))
from mistune.util import expand_leading_tab

for width in (2, 4, 8):
    assert expand_leading_tab("\tA\n \tB\ntext\tC", width) == (
        " " * width + "A\n" + " " * width + "B\ntext\tC"
    )
source = ("ordinary Markdown paragraph with café and heading\n" * 2500).rstrip()
assert expand_leading_tab(source) == source
candidate = timeit.repeat(lambda: expand_leading_tab(source), number=15, repeat=7)
reference = timeit.repeat(lambda: "\t" in source, number=15, repeat=7)
ratio = statistics.median(candidate) / max(statistics.median(reference), 1e-9)
if "--measure" in sys.argv:
    print(
        json.dumps({"candidate_seconds": candidate, "reference_seconds": reference, "ratio": ratio})
    )
else:
    assert ratio <= 8, (
        "Tab expansion on ordinary text must stay within 8x a same-input scan (median of seven samples)."
    )
    print("OK")
