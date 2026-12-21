from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import json, hashlib

c = json.loads(Path("config.json").read_text())
name = c["id"]
dist = Path("dist")
dist.mkdir(exist_ok=True)
path = dist / (name + "-" + c["version"] + ".zip")
with ZipFile(path, "w", ZIP_DEFLATED) as z:
    for f in [
        Path("config.json"),
        *Path(".").glob("LICENSE*"),
        *(
            f
            for d in ("static", "storage", "wasm", "ui")
            for f in sorted(Path(d).rglob("*"))
            if f.is_file()
        ),
    ]:
        z.write(f, name + "/" + str(f))
(dist / "SHA256SUMS").write_text(
    hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name + "\n"
)
