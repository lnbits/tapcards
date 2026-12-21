from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import json
import hashlib
import os

c = json.loads(Path("config.json").read_text())
name = c["id"]
dist = Path("dist")
dist.mkdir(exist_ok=True)
path = dist / (name + "-" + c["version"] + ".zip")
with ZipFile(path, "w", ZIP_DEFLATED) as z:
    # Use the same locked NIP-44 implementation as the target LNbits UI.
    modules = Path(os.environ["LNBITS_CORE_PATH"]) / "node_modules"
    z.write(
        modules / "nostr-tools/lib/nostr.bundle.js", name + "/static/nostr.bundle.js"
    )
    for package in (
        "nostr-tools",
        "@noble/ciphers",
        "@noble/curves",
        "@noble/hashes",
        "@scure/base",
    ):
        z.write(
            modules / package / "LICENSE",
            name + "/LICENSE." + package.replace("/", "-"),
        )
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
