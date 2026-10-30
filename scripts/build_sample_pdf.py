"""Build evals/corpus/hr/benefits.pdf with no third-party dependency (reproducible sample)."""

from __future__ import annotations

import sys
from pathlib import Path

LINES = [
    "Employee Benefits Summary",
    "",
    "Health insurance: the company pays 80 percent of the premium for employees",
    "and 50 percent of the premium for dependents.",
    "Retirement: the company matches 401(k) contributions up to 4 percent of salary.",
    "Learning budget: each employee has 1,500 USD per year for courses and books.",
    "Wellness: a gym stipend of 30 USD per month is available.",
    "Support: the employee assistance program is available 24 hours a day.",
]


def esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build() -> bytes:
    ops = ["BT", "/F1 12 Tf", "14 TL", "72 740 Td"]
    for line in LINES:
        ops.append(f"({esc(line)}) Tj T*")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "evals/corpus/hr/benefits.pdf")
    target.write_bytes(build())
    print(f"wrote {target} ({target.stat().st_size} bytes)")
