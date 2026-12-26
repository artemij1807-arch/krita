# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a reproducible plugin ZIP, including explicit directory for Krita's importer."""
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT.parents[2]/"Cortex-Agent.zip"
with ZipFile(OUT, "w") as archive:
    archive.writestr(ZipInfo("cortex/"), b"")
    archive.writestr(ZipInfo("cortex.desktop"), (ROOT/"kritapykrita_cortex.desktop").read_bytes())
    for path in sorted(ROOT.glob("*.py")):
        archive.writestr(ZipInfo("cortex/"+path.name), path.read_bytes(), compress_type=ZIP_DEFLATED)
    for path in [ROOT/"README.md", *[ROOT.parents[2]/name for name in ("AGENTS.md", "ART_WORKFLOW.md", "LIGHT_AND_FORM.md", "VISUAL_CRITIC.md")]]:
        archive.writestr(ZipInfo("cortex/"+path.name), path.read_bytes(), compress_type=ZIP_DEFLATED)
print(OUT)
