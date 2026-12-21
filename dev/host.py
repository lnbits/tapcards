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
                raise RuntimeError(f"{EXT} request failed: {result.status_code}")
            return result.json()

        board = await call("GET", "/dashboard")
        assert "entries" in board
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
        import nostr_sdk as nip

        async def encrypt_import(fields):
            request = await call("POST", "/manage", dict(action="prepare"))
            assert set(request) == {"nonce", "publicKey"}
            ephemeral = nip.Keys.generate()
            ciphertext = await nip.NostrSigner.keys(ephemeral).nip44_encrypt(
                nip.PublicKey.parse(request["publicKey"]),
                json.dumps(dict(fields, nonce=request["nonce"])),
            )
            return dict(
                action="import",
                nonce=request["nonce"],
                ciphertext=ciphertext,
                sender=ephemeral.public_key().to_hex(),
            )

        encrypted = await encrypt_import(data)
        entry = await call("POST", "/manage", encrypted)
        assert entry["active"] and "k1" not in entry
        assert (await api.post(url + "/manage", json=encrypted)).status_code == 400
        assert (
            await api.post(url + "/manage", json=await encrypt_import(data))
        ).status_code == 400
        invalid = dict(data, uid="+1020304050607", k1="", k2="")
        assert (await api.post(url + "/manage", json=invalid)).status_code == 400
        generated = await call(
            "POST",
            "/manage",
            dict(data, uid="11223344556677", title="Generated", k1="", k2=""),
        )
        assert generated["active"] is False
        from lnbits.settings import settings

        # The first-install endpoint closes registration. Enable one second
        # account in this disposable host to test cross-owner access.
        settings.lnbits_allow_new_accounts = True
        settings.lnbits_allowed_users = []
        async with httpx.AsyncClient(
            base_url=base, trust_env=False, timeout=60
        ) as peer:
            password = secrets.token_hex(18)
            login = await peer.post(
                "/api/v1/auth/register",
                json=dict(
                    username="other", password=password, password_repeat=password
                ),
            )
            peer.headers["Authorization"] = (
                "Bearer " + login.raise_for_status().json()["access_token"]
            )
            (await peer.put(endpoint + "/enable")).raise_for_status()
            other_board = (await peer.get(url + "/dashboard")).raise_for_status().json()
            assert not other_board["entries"] and not other_board["orders"]
            access = await call(
                "POST",
                "/manage",
                dict(action="authorize", id=generated["id"], format="uid-post"),
            )
            params = dict(
                action="provision",
                id=generated["id"],
                format="uid-post",
                UID=generated["uid"],
                token=access["token"],
            )
            assert (await peer.post(url + "/manage", json=params)).status_code == 400
            assert (
                await peer.post(
                    url + "/manage", json=dict(action="toggle", id=entry["id"])
                )
            ).status_code == 400
            assert (
                await peer.get(url + "/dashboard", params={"card": entry["id"]})
            ).status_code == 400
            assert (
                await api.post(url + "/manage", json=dict(params, uid=generated["uid"]))
            ).status_code == 400
            assert (
                await api.post(url + "/manage", json=dict(params, format="other"))
            ).status_code == 400
            assert (
                await api.post(url + "/manage", json=dict(params, UID="00000000000000"))
            ).status_code == 400
            writer = await call("POST", "/manage", params)
            assert writer["PROTOCOL_NAME"] == "NEW_BOLT_CARD_RESPONSE"
            assert writer["PROTOCOL_VERSION"] == "1"
            assert writer["LNURLW"] == writer["LNURLW_BASE"]
            assert writer["LNURLW"].startswith("LNURLW://")
            assert writer["K1"] == writer["K3"] and writer["K2"] == writer["K4"]
            assert (await api.post(url + "/manage", json=params)).status_code == 400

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
            assert payload["protocol_name"] == "new_bolt_card_response"
            assert payload["lnurlw_base"].startswith("lnurlw://")
            assert all(
                payload[k] == writer[k.upper()] for k in ("k0", "k1", "k2", "k3", "k4")
            )
            assert all(len(payload[k]) == 32 for k in ["k0", "k1", "k2"])
            assert len({payload["k0"], payload["k1"], payload["k2"]}) == 3
            assert (payload.get("action") == "wipe") == wipe
            assert (await api.post(url + "/manage", json=params)).status_code == 400
            dashboard = json.dumps(await call("GET", "/dashboard"))
            assert all(payload[k] not in dashboard for k in ["k0", "k1", "k2"])
            assert access["token"] not in dashboard

        async def change_card(action, **kw):
            return await call(
                "POST", "/manage", dict(action=action, id=generated["id"], **kw)
            )

        async def blocked(action, **kw):
            assert (
                await api.post(
                    url + "/manage", json=dict(action=action, id=generated["id"], **kw)
                )
            ).status_code == 400

        await blocked("toggle")
        await blocked("authorize", wipe=False)
        retry = await change_card("authorize", wipe=True)
        recovered = await change_card(
            "provision", wipe=True, uid=generated["uid"], token=retry["token"]
        )
        assert recovered == payload
        uid_auth = await change_card("authorize", wipe=True, format="uid-post")
        uid_wipe = await change_card(
            "provision",
            wipe=True,
            format="uid-post",
            UID=generated["uid"],
            token=uid_auth["token"],
        )
        assert uid_wipe["action"] == "wipe"
        rotation = await change_card("rotate")
        assert (
            rotation["unprovisioned"]
            and not rotation["active"]
            and not rotation["wipePending"]
        )
        await blocked("rotate")
        await blocked("toggle")
        auth = await change_card("authorize", wipe=False)
        fresh = await change_card(
            "provision", uid=generated["uid"], token=auth["token"]
        )
        assert all(fresh[k] != payload[k] for k in ("k0", "k1", "k2"))
        await change_card("retire")
        await blocked("toggle")
        await blocked("authorize", wipe=True)
        print(
            "Verified UID binding, owner-only provisioning, replay rejection and wipe"
        )

        path = "/view/" + entry["id"]
        shown = await call("GET", path)
        assert "wallet" not in shown and "secret" not in shown and ("k1" not in shown)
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
            concurrent = await asyncio.gather(
                *(buyer.get(claim["callback"], params=params) for _ in range(2))
            )
            assert sorted(
                r.raise_for_status().json()["status"] for r in concurrent
            ) == ["ERROR", "OK"]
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
        fresh_bill = await create_invoice(
            wallet_id=dest["id"], amount=5, memo="Revoked tap"
        )
        assert (
            await api.get(
                revoked["callback"], params=dict(k1=revoked["k1"], pr=fresh_bill.bolt11)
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
            next(e for e in board["entries"] if e["id"] == entry["id"])["spentMsat"]
            == 10000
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

        def missing_reference(payment):
            return _pay_invoice_response(payment).model_copy(
                update=dict(
                    ok=False,
                    checking_id=None,
                    payment_hash=None,
                    amount_msat=0,
                    status=None,
                    success=False,
                )
            )

        lost = await call("GET", simulated_scan(last + 4))
        paid = await create_invoice(
            wallet_id=dest["id"], amount=5, memo="Lost response"
        )
        with patch(
            "lnbits.core.wasm_ext.api.host._pay_invoice_response", missing_reference
        ):
            res = await api.get(
                lost["callback"], params=dict(k1=lost["k1"], pr=paid.bolt11)
            )
            assert res.json()["status"] == "ERROR"
        identifier = urlsplit(lost["callback"]).path.split("/")[-1]
        # Lose the checking ID and lag the initial outgoing history snapshot.
        # Release only after a refresh and a second matching, final debit.
        from lnbits.core.crud.payments import get_payments_paginated

        debit_reads = []

        async def lag_first_read(**kwargs):
            page = await get_payments_paginated(**kwargs)
            if kwargs.get("outgoing") and kwargs["wallet_id"] == wallet["id"]:
                for item in page.data:
                    if item.payment_hash == paid.payment_hash:
                        if not debit_reads:
                            item.status = "pending"
                        debit_reads.append(item.status)
            return page

        with patch("lnbits.core.crud.payments.get_payments_paginated", lag_first_read):
            reconciled = await call(
                "POST", "/manage", dict(action="reconcile", id=identifier)
            )
        assert reconciled["status"] == "claimed"
        assert debit_reads == ["pending", "success"]

        # A matching incoming payment in the card wallet is never a payout.
        unknown = await call("GET", simulated_scan(last + 5))
        other = await create_invoice(
            wallet_id=wallet["id"], amount=2, memo="Incoming only"
        )
        res = await api.get(
            unknown["callback"], params=dict(k1=unknown["k1"], pr=other.bolt11)
        )
        assert res.json()["status"] == "ERROR"
        unknown_id = urlsplit(unknown["callback"]).path.split("/")[-1]
        async with httpx.AsyncClient(
            base_url=base, headers={"X-Api-Key": dest["adminkey"]}, trust_env=False
        ) as sender:
            (
                await sender.post(
                    "/api/v1/payments", json={"out": True, "bolt11": other.bolt11}
                )
            ).raise_for_status()
        assert (
            await api.post(
                url + "/manage", json=dict(action="reconcile", id=unknown_id)
            )
        ).status_code == 400
        board = await call("GET", "/dashboard")
        assert (
            next(o for o in board["orders"] if o["id"] == unknown_id)["status"]
            == "reserved"
        )
        assert (
            next(e for e in board["entries"] if e["id"] == entry["id"])["spentMsat"]
            == 32000
        )
        assert (await call("GET", simulated_scan(last + 6)))["maxWithdrawable"] == 18000
        print("Verified disabled tap, definite failure, pending and recovered payout")
        assert (await call("GET", simulated_scan(last + 4)))["status"] == "ERROR"

        # Create a signed fractional invoice directly on this isolated FakeWallet.
        # The core invoice-creation API otherwise converts sat amounts to whole sats.
        from lnbits.core.crud.wallets import get_wallet
        from lnbits.wallets import get_funding_source
        from lnbits.wallets.fake import FakeWallet
        from decimal import Decimal
        from lnbits.bolt11 import decode

        funding = get_funding_source()
        assert isinstance(funding, FakeWallet)
        await call(
            "POST",
            "/manage",
            dict(
                action="edit",
                id=entry["id"],
                title="Fixture",
                limit="20.125",
                daily="34.001",
            ),
        )
        fractional = await call("GET", simulated_scan(last + 7))
        assert fractional["maxWithdrawable"] == 2001

        async def bill_msat(msat):
            bill = await funding.create_invoice(
                Decimal(msat) / 1000, memo="Fractional fixture"
            )
            assert bill.ok and decode(bill.payment_request).amount_msat == msat
            return bill.payment_request

        before = (await get_wallet(wallet["id"])).balance_msat
        excessive = await bill_msat(2002)
        assert (
            await api.get(
                fractional["callback"], params=dict(k1=fractional["k1"], pr=excessive)
            )
        ).json()["status"] == "ERROR"
        assert (await get_wallet(wallet["id"])).balance_msat == before
        exact = await bill_msat(2001)
        result = await api.get(
            fractional["callback"], params=dict(k1=fractional["k1"], pr=exact)
        )
        assert result.json()["status"] == "OK"
        assert before - (await get_wallet(wallet["id"])).balance_msat == 2001
        assert (await call("GET", simulated_scan(last + 8)))["status"] == "ERROR"
        filtered = await call(
            "GET", "/dashboard?card=" + entry["id"] + "&wallet=" + wallet["id"]
        )
        card = next(e for e in filtered["entries"] if e["id"] == entry["id"])
        assert card["remainingMsat"] == 0 and card["todayMsat"] == 34001
        assert all(o["parent"] == entry["id"] for o in filtered["orders"])
        assert any(
            o["status"] == "claimed" and o["claimedMsat"] == 2001
            for o in filtered["orders"]
        )
        print("Verified strict daily budget and exact fractional FakeWallet payout")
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
        checkout = "/submit/" + entry["id"]
        attempt = "ab" * 16
        recovery = dict(attempt=attempt, recoverOnly=True)
        assert await call("POST", checkout, recovery) == {}
        topup = await call("POST", checkout, dict(sats=3, attempt=attempt))
        for args in [dict(sats=3, attempt=attempt), recovery]:
            repeated = await call("POST", checkout, args)
            assert repeated["pr"] == topup["pr"] and repeated["id"] == topup["id"]
        assert (
            await api.post(url + checkout, json=dict(sats=4, attempt=attempt))
        ).status_code == 400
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
        from lnbits.core.services.payments import create_payment_request

        interrupted_invoices = []

        async def interrupt_invoice(*args, **kwargs):
            payment = await create_payment_request(*args, **kwargs)
            interrupted_invoices.append(payment)
            raise ValueError("Simulated lost invoice result")

        request = dict(attempt="21" * 16, sats=3)
        with patch(
            "lnbits.core.services.payments.create_payment_request", interrupt_invoice
        ):
            assert (await api.post(url + checkout, json=request)).is_error
        waiting = await call("POST", checkout, request)
        assert waiting["status"] == "issuing" and not waiting["pr"]
        assert len(interrupted_invoices) == 1
        original_invoice = interrupted_invoices[0]
        with patch(
            "lnbits.core.services.payments.create_payment_request", interrupt_invoice
        ):
            request2 = dict(attempt="23" * 16, sats=2)
            assert (await api.post(url + checkout, json=request2)).is_error
        waiting2 = await call("POST", checkout, request2)
        found = await call("POST", "/manage", dict(action="find", id=waiting2["id"]))
        assert found["status"] == "pending" and not found["pr"]
        refreshed = await call(
            "POST", "/manage", dict(action="refresh", id=waiting2["id"])
        )
        assert refreshed["status"] in ("pending", "failed")
        recover = dict(action="recover", id=waiting["id"])
        wrong = await api.post(
            url + "/manage", json=dict(recover, hash=other.payment_hash)
        )
        assert wrong.is_error
        waiting_status = await call(
            "POST", "/manage", dict(recover, hash=original_invoice.payment_hash)
        )
        assert waiting_status["status"] == "pending"
        async with httpx.AsyncClient(
            base_url=base, headers={"X-Api-Key": dest["adminkey"]}, trust_env=False
        ) as sender:
            (
                await sender.post(
                    "/api/v1/payments",
                    json={"out": True, "bolt11": original_invoice.bolt11},
                )
            ).raise_for_status()
        assert (await call("GET", "/receipt/" + waiting["id"]))["status"] == "settled"
        print("Verified interrupted issuance, source-bound recovery and settlement")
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
