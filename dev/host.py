"""Exercise the actual LNbits extension manager in a disposable FakeWallet server."""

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
from unittest.mock import patch
import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
CORE = Path(os.environ["LNBITS_CORE_PATH"]).resolve()
CONFIG = json.loads((ROOT / "config.json").read_text())
EXT, VERSION = (CONFIG["id"], CONFIG["version"])
ZIP = ROOT / "dist" / f"{EXT}-{VERSION}.zip"
REGISTRY = "https://raw.githubusercontent.com/lnbits/lnbits-extensions-wasm/main/extensions-dev.json"
PUBLISHED = False
SOURCE = REGISTRY if PUBLISHED else "https://fixtures.invalid/extensions-dev.json"
ORIGINAL = None
ORIGINAL_MANIFEST = "https://fixtures.invalid/python.json"


def local_artifacts():
    """Only substitute external fixture bytes. The installer checks the digest."""
    from lnbits.core.models import extensions
    from wasmtime import Engine
    from wasmtime.component import Component

    with ZipFile(ZIP) as archive:
        engine = Engine()
        module = Component(engine, archive.read(f"{EXT}/" + CONFIG["wasm"]["module"]))
        exports = module.type.exports(engine)
        for export in CONFIG["wasm"]["exports"]:
            assert export["name"] in exports, export
    archive_url = f"https://fixtures.invalid/{ZIP.name}"
    details_url = "https://fixtures.invalid/config.json"
    release = dict(
        CONFIG,
        archive=archive_url,
        details_link=details_url,
        hash=hashlib.sha256(ZIP.read_bytes()).hexdigest(),
        repo=f"https://github.com/lnbits/{EXT}",
    )
    metadata = {SOURCE: {"extensions": [release]}, details_url: CONFIG}
    archives = {archive_url: ZIP}

    async def fetch(url, error_msg):
        return metadata[url]

    async def download(url, save_path):
        save_path.write_bytes(archives[url].read_bytes())

    extensions.extension_metadata_get = fetch
    extensions.download_url_async = download


async def run_tests(base):
    manager = "/api/v1/extension"
    endpoint = f"{manager}/{EXT}"
    async with httpx.AsyncClient(base_url=base, timeout=90, trust_env=False) as api:
        password = secrets.token_hex(18)
        login = await api.put(
            "/api/v1/auth/first_install",
            json={
                "username": "extension_admin",
                "password": password,
                "password_repeat": password,
                "first_install_token": "",
            },
        )
        token = login.raise_for_status().json()["access_token"]
        api.headers["Authorization"] = f"Bearer {token}"
        releases = (await api.get(endpoint + "/releases")).raise_for_status().json()
        matches = [
            r
            for r in releases
            if r["version"] == VERSION and r["source_repo"] == SOURCE
        ]
        assert len(matches) == 1, releases
        release = matches[0]
        assert release["hash"] == hashlib.sha256(ZIP.read_bytes()).hexdigest()
        assert {p["id"] for p in release["permissions"]} == {
            p["id"] for p in CONFIG["permissions"]
        }
        response = await api.post(
            manager,
            json={
                "ext_id": EXT,
                "archive": release["archive"],
                "source_repo": SOURCE,
                "version": VERSION,
                "permissions": release["permissions"],
            },
        )
        if response.is_error:
            raise RuntimeError(
                f"Install failed ({response.status_code}) {response.text[:400]}"
            )
        for action in ("deactivate", "activate", "enable"):
            result = await api.put(f"{endpoint}/{action}")
            assert result.raise_for_status().json()["success"], action
        print("Verified installation, permissions and reactivation", EXT, flush=True)
        url = "/api/v1/ext/" + EXT
        wallet = (
            (await api.post("/api/v1/wallet", json={"name": "Test"}))
            .raise_for_status()
            .json()
        )

        async def call(method, route, payload=None):
            result = await api.request(method, url + route, json=payload)
            if result.is_error:
                raise RuntimeError(
                    f"{EXT} {route}: {result.status_code} {result.text[:300]}"
                )
            return result.json()

        board = await call("GET", "/dashboard")
        assert "entries" in board, board
        data = dict(
            action="create",
            title="Fixture",
            wallet=wallet["id"],
            origin=base,
            description="Test",
            limit=20,
            uid="01020304050607",
            k1="22" * 16,
            k2="11" * 16,
            daily=50,
        )
        entry = await call("POST", "/manage", data)
        assert entry["active"], entry
        assert (await api.post(url + "/manage", json=data)).status_code == 400
        generated = await call(
            "POST",
            "/manage",
            dict(data, uid="11223344556677", title="Generated", k1="", k2=""),
        )
        assert generated["active"] is False
        for wipe in [False, True]:
            access = await call(
                "POST",
                "/manage",
                dict(action="authorize", id=generated["id"], wipe=wipe),
            )
            params = dict(
                action="provision",
                id=generated["id"],
                uid=generated["uid"],
                token=access["token"],
                wipe=wipe,
            )
            async with httpx.AsyncClient(base_url=base, trust_env=False) as guest:
                assert (await guest.post(url + "/manage", json=params)).status_code in (
                    401,
                    403,
                )
            for bad in [
                dict(params, uid="00000000000000"),
                dict(params, wipe=not wipe),
                dict(params, token="bad"),
            ]:
                assert (await api.post(url + "/manage", json=bad)).status_code == 400
            payload = await call("POST", "/manage", params)
            assert all(len(payload[k]) == 32 for k in ["k0", "k1", "k2"])
            assert len({payload["k0"], payload["k1"], payload["k2"]}) == 3
            assert (payload.get("action") == "wipe") == wipe
            assert (await api.post(url + "/manage", json=params)).status_code == 400
            dashboard = json.dumps(await call("GET", "/dashboard"))
            assert all(payload[k] not in dashboard for k in ["k0", "k1", "k2"])
            assert access["token"] not in dashboard
        assert (
            await api.post(
                url + "/manage", json=dict(action="toggle", id=generated["id"])
            )
        ).status_code == 400
        print(
            "Verified UID binding, owner-only provisioning, replay rejection and wipe"
        )

        path = "/view/" + entry["id"]
        shown = await call("GET", path)
        assert (
            "wallet" not in shown and "secret" not in shown and ("k1" not in shown)
        ), shown
        scan = (
            "/scan/"
            + entry["id"]
            + "?p=dfa30b30ac5fbbb74850c14809871006&c=d407f0c09084a884"
        )
        assert (await call("GET", scan[:-1] + "5"))["status"] == "ERROR"
        claim = await call("GET", scan)
        assert claim["tag"] == "withdrawRequest"
        assert (await call("GET", scan))["status"] == "ERROR"
        (
            await api.put(
                "/users/api/v1/balance", json={"id": wallet["id"], "amount": 500}
            )
        ).raise_for_status()
        (
            await api.post(
                endpoint + "/permissions/background-payment",
                json={
                    "wallet_id": wallet["id"],
                    "max_amount": 25,
                    "destination_policy": "external_allowed",
                },
            )
        ).raise_for_status()
        dest = (
            (await api.post("/api/v1/wallet", json={"name": "Destination"}))
            .raise_for_status()
            .json()
        )
        async with httpx.AsyncClient(
            base_url=base,
            headers={"X-Api-Key": dest["adminkey"]},
            trust_env=False,
            timeout=30,
        ) as buyer:
            bill = (
                (
                    await buyer.post(
                        "/api/v1/payments",
                        json={"out": False, "amount": 10, "memo": "test claim"},
                    )
                )
                .raise_for_status()
                .json()
            )
            params = {"k1": claim["k1"], "pr": bill["bolt11"]}
            redemption = (
                (await buyer.get(claim["callback"], params=params))
                .raise_for_status()
                .json()
            )
            assert redemption["status"] == "OK", redemption
            duplicate = (
                (await buyer.get(claim["callback"], params=params))
                .raise_for_status()
                .json()
            )
            assert duplicate["status"] == "ERROR", duplicate
            assert (await buyer.get("/api/v1/wallet")).json()["balance"] == 10000
        print("Verified single-use withdrawal", EXT, flush=True)
        from urllib.parse import urlsplit
        from lnbits.core.services import create_invoice
        from lnbits.core.wasm_ext.api.host import _pay_invoice_response
        from types import SimpleNamespace
        from Cryptodome.Cipher import AES
        from Cryptodome.Hash import CMAC
        from unittest.mock import patch

        def simulated_scan(counter):
            def cmac(key, message):
                mac = CMAC.new(key, ciphermod=AES)
                mac.update(message)
                return mac.digest()

            block = bytes.fromhex(data["uid"]) + counter.to_bytes(3, "little")
            picc = AES.new(bytes.fromhex(data["k1"]), AES.MODE_ECB).encrypt(
                bytes([0xC7]) + block + bytes(5)
            )
            session = cmac(
                bytes.fromhex(data["k2"]), bytes.fromhex("3cc300010080") + block
            )
            proof = cmac(session, b"")[1::2]
            return f"/scan/{entry['id']}?p={picc.hex()}&c={proof.hex()}"

        last = (await call("GET", "/dashboard"))["orders"][0]["counter"]
        revoked = await call("GET", simulated_scan(last + 1))
        for _ in range(2):
            await call("POST", "/manage", dict(id=entry["id"], action="toggle"))
        assert (
            await api.get(
                revoked["callback"], params=dict(k1=revoked["k1"], pr=bill["bolt11"])
            )
        ).json()["status"] == "ERROR"

        failed = await call("GET", simulated_scan(last + 2))
        bad = await create_invoice(
            wallet_id=dest["id"], amount=15, memo="Simulated failure"
        )

        async def decline(**kwargs):
            return SimpleNamespace(
                checking_id="failed",
                payment_hash=bad.payment_hash,
                status="failed",
                amount=-15000,
                fee=0,
                pending=False,
                success=False,
            )

        with patch("lnbits.core.services.payments.pay_invoice", decline):
            res = await api.get(
                failed["callback"], params=dict(k1=failed["k1"], pr=bad.bolt11)
            )
            assert res.json()["status"] == "ERROR"
        board = await call("GET", "/dashboard")
        assert any(o["status"] == "failed" for o in board["orders"])
        assert (
            next(e for e in board["entries"] if e["id"] == entry["id"])["spent"] == 10
        )
        pending = await call("GET", simulated_scan(last + 3))
        payout = await create_invoice(
            wallet_id=dest["id"], amount=15, memo="Check reservation"
        )

        def uncertain(payment):
            return _pay_invoice_response(payment).model_copy(
                update=dict(status="pending", pending=True, success=False)
            )

        with patch("lnbits.core.wasm_ext.api.host._pay_invoice_response", uncertain):
            res = await api.get(
                pending["callback"], params=dict(k1=pending["k1"], pr=payout.bolt11)
            )
            assert res.json()["status"] == "ERROR"
        hit = urlsplit(pending["callback"]).path.split("/")[-1]
        assert (
            await api.get(
                pending["callback"], params=dict(k1=pending["k1"], pr=payout.bolt11)
            )
        ).json()["status"] == "ERROR"
        result = await call("POST", "/manage", dict(action="reconcile", id=hit))
        assert result["status"] == "claimed"
        assert (
            await api.post(url + "/manage", json=dict(action="reconcile", id=hit))
        ).status_code == 400
        print("Verified disabled tap, definite failure, pending and recovered payout")
        path = urlsplit(claim["payLink"]).path
        refund = (await api.get(path)).raise_for_status().json()
        assert refund["tag"] == "payRequest"
        for bad_amount in [999, 1001, 21000]:
            assert (
                await api.get(refund["callback"], params={"amount": bad_amount})
            ).json()["status"] == "ERROR"
        back = (
            (await api.get(refund["callback"], params={"amount": 5000}))
            .raise_for_status()
            .json()
        )
        topup = await call("POST", "/submit/" + entry["id"], {"sats": 3})
        async with httpx.AsyncClient(
            base_url=base,
            headers={"X-Api-Key": dest["adminkey"]},
            trust_env=False,
            timeout=30,
        ) as payer:
            for item in [back, topup]:
                receipt = "/receipt/" + item["id"]
                assert (await call("GET", receipt))["status"] == "pending"
                (
                    await payer.post(
                        "/api/v1/payments", json={"out": True, "bolt11": item["pr"]}
                    )
                ).raise_for_status()
                async with asyncio.timeout(10):
                    while (await call("GET", receipt))["status"] != "settled":
                        await asyncio.sleep(0.1)
                assert (await call("GET", receipt))["status"] == "settled"
        history = (await call("GET", "/dashboard"))["orders"]
        assert sorted(o["kind"] for o in history if o["status"] == "settled") == [
            "refund",
            "top-up",
        ]
        assert all("challenge" not in o for o in history)
        print("Verified refund payLink, top-up and stable history")

        print("Verified owner and public routes", EXT, flush=True)
        browser = await asyncio.create_subprocess_exec(
            "node",
            "dev/browser.mjs",
            cwd=ROOT,
            env=dict(
                os.environ, BASE_URL=base, ADMIN_TOKEN=token, ENTRY_ID=entry["id"]
            ),
        )
        if await browser.wait():
            raise RuntimeError("Browser verification failed")


async def test_server(data):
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
            LNBITS_EXTENSIONS_MANIFESTS=json.dumps(
                [ORIGINAL_MANIFEST] if ORIGINAL else []
            ),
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

        assert Path(settings.lnbits_path).resolve() == CORE / "lnbits"
        assert settings.lnbits_backend_wallet_class == "FakeWallet"
        if not PUBLISHED:
            local_artifacts()
        from lnbits.core import tasks
        from lnbits.utils import exchange_rates

        async def test_price(currency):
            return 100000.0

        async def test_rates(currency):
            return [("fixture", 100000.0)]

        tasks.btc_price_from_aggregator = exchange_rates.btc_price_from_aggregator = (
            test_price
        )
        tasks.btc_rates = exchange_rates.btc_rates = test_rates
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level="warning"))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(90):
                while not server.started:
                    if serving.done():
                        raise RuntimeError("Core failed to start")
                    await asyncio.sleep(0.05)
            await run_tests(base)
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, 15)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as data:
        asyncio.run(test_server(data))
