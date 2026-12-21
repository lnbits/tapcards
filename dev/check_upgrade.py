"""Install the previous GitHub ZIP and upgrade populated FakeWallet storage."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
from zipfile import ZipFile

import httpx
import uvicorn

CORE = Path(os.environ["LNBITS_CORE_PATH"]).resolve()
SOURCE = "https://fixtures.invalid/extensions-dev.json"
EXT = "tapcards"
PREVIOUS_SHA256 = "0e80dd267e1bac193d2593299d4fdf29c135b2dc3726346c2d61751cac942416"
OLD, NEW = [Path(p).resolve() for p in sys.argv[1:]]
assert hashlib.sha256(OLD.read_bytes()).hexdigest() == PREVIOUS_SHA256


def fixtures():
    from lnbits.core.models import extensions

    releases, archives = [], {}
    metadata = {SOURCE: {"extensions": releases}}
    for path in (OLD, NEW):
        with ZipFile(path) as z:
            config = json.loads(z.read(f"{EXT}/config.json"))
            assert config["id"] == EXT and config["extension_type"] == "wasm"
            assert z.read(f"{EXT}/" + config["wasm"]["module"]).startswith(b"\0asm")
        prefix = f"https://fixtures.invalid/v{config['version']}/"
        release = dict(
            config,
            archive=prefix + path.name,
            details_link=prefix + "config.json",
            hash=hashlib.sha256(path.read_bytes()).hexdigest(),
            repo=f"https://github.com/lnbits/{EXT}",
        )
        releases.append(release)
        metadata[release["details_link"]] = config
        archives[release["archive"]] = path.read_bytes()

    async def fetch(url, error_msg):
        return metadata[url]

    async def download(url, save_path):
        save_path.write_bytes(archives[url])

    extensions.extension_metadata_get = fetch
    extensions.download_url_async = download
    return releases


async def exercise(base, releases):
    manager = "/api/v1/extension"
    endpoint = f"{manager}/{EXT}"
    url = f"/api/v1/ext/{EXT}"
    async with httpx.AsyncClient(base_url=base, timeout=120, trust_env=False) as api:
        password = secrets.token_hex(18)
        login = await api.put(
            "/api/v1/auth/first_install",
            json={
                "username": "upgrade_admin",
                "password": password,
                "password_repeat": password,
                "first_install_token": "",
            },
        )
        token = login.raise_for_status().json()["access_token"]
        api.headers["Authorization"] = f"Bearer {token}"

        async def install(expected):
            available = (
                (await api.get(endpoint + "/releases")).raise_for_status().json()
            )
            (release,) = [r for r in available if r["hash"] == expected["hash"]]
            assert {p["id"] for p in release["permissions"]} == {
                p["id"] for p in expected["permissions"]
            }

            result = await api.post(
                manager,
                json=dict(
                    ext_id=EXT,
                    archive=release["archive"],
                    source_repo=SOURCE,
                    version=release["version"],
                    permissions=release["permissions"],
                ),
            )
            result.raise_for_status()
            for action in ("deactivate", "activate", "enable"):
                result = await api.put(f"{endpoint}/{action}")
                assert result.raise_for_status().json()["success"]
            print("Installed and reactivated", EXT, release["version"], flush=True)

        async def call(route, data=None):
            response = await api.request(
                "POST" if data is not None else "GET", url + route, json=data
            )
            value = response.raise_for_status().json()
            if isinstance(value, dict) and "ok" in value:
                assert value["ok"]
                return value["data"]
            return value

        await install(releases[0])
        wallet = (
            (await api.post("/api/v1/wallet", json={"name": "Upgrade"}))
            .raise_for_status()
            .json()["id"]
        )
        entry = await call(
            "/manage",
            dict(
                action="create",
                title="Upgrade",
                wallet=wallet,
                description="Fixture",
                origin=base,
                uid="01020304050607",
                limit=10,
                daily=30,
            ),
        )
        assert entry["id"]
        await install(releases[1])
        (restored,) = [
            e for e in (await call("/dashboard"))["entries"] if e["id"] == entry["id"]
        ]
        for field in ("title", "active", "uid"):
            assert restored[field] == entry[field]
        print("Verified stored data after upgrade", EXT, flush=True)


async def server(data):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        os.environ.update(
            HOST="127.0.0.1",
            PORT=str(port),
            LNBITS_BASEURL=base,
            LNBITS_BACKEND_WALLET_CLASS="FakeWallet",
            LNBITS_ADMIN_UI="true",
            LNBITS_ALLOW_NEW_ACCOUNTS="true",
            LNBITS_DATA_FOLDER=data,
            LNBITS_DATABASE_URL="",
            LNBITS_EXTENSIONS_PATH=data,
            LNBITS_WASM_EXTENSIONS_PATH=f"{data}/wasm_extensions",
            LNBITS_EXTENSIONS_MANIFESTS="[]",
            LNBITS_EXTENSIONS_DEFAULT_INSTALL="[]",
            LNBITS_WASM_EXTENSIONS_MANIFESTS=json.dumps([SOURCE]),
            AUTH_HTTPS_ONLY="false",
            DEBUG="false",
            LNBITS_ENABLE_LOG_TO_FILE="false",
        )
        os.chdir(CORE)
        sys.path.insert(0, str(CORE))
        from lnbits.app import create_app
        from lnbits.settings import settings
        from lnbits.core import tasks
        from lnbits.utils import exchange_rates

        assert Path(settings.lnbits_path).resolve() == CORE / "lnbits"
        assert settings.lnbits_backend_wallet_class == "FakeWallet"

        async def price(currency):
            return 100000.0

        async def rates(currency):
            return [("fixture", 100000.0)]

        tasks.btc_price_from_aggregator = exchange_rates.btc_price_from_aggregator = (
            price
        )
        tasks.btc_rates = exchange_rates.btc_rates = rates
        releases = fixtures()
        app = uvicorn.Server(uvicorn.Config(create_app(), log_level="warning"))
        serving = asyncio.create_task(app.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(90):
                while not app.started:
                    if serving.done():
                        raise RuntimeError("Core failed to start")
                    await asyncio.sleep(0.05)
            await exercise(base, releases)
        finally:
            app.should_exit = True
            await asyncio.wait_for(serving, 15)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as data:
        asyncio.run(server(data))
