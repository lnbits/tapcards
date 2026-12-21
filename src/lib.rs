use lnbits::extension::host as h;
use serde_json::{Value as V, json};
wit_bindgen::generate!({path:"wasm/tapcards.wit",world:"tapcards", generate_all});
type Res<T = V> = Result<T, &'static str>;
const APP: &str = "tapcards";
const E: &str = "entries";
const O: &str = "orders";
fn id() -> String {
    h::random_id(&h::RandomIdRequest { prefix: "r".into() }).id
}
fn now() -> u64 {
    h::now().timestamp
}
fn text<'a>(v: &'a V, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("").trim()
}
fn field<'a>(v: &'a V, k: &str) -> Res<&'a str> {
    let t = text(v, k);
    if t.is_empty() || t.len() > 2000 {
        return Err("Missing or invalid field");
    }
    Ok(t)
}
fn num(v: &V, k: &str) -> u64 {
    v[k].as_u64()
        .or_else(|| text(v, k).parse().ok())
        .unwrap_or_default()
}
fn bounded(v: &V, k: &str, max: u64) -> Res<u64> {
    let n = num(v, k);
    if n == 0 || n > max {
        Err("Amount out of range")
    } else {
        Ok(n)
    }
}
fn tx<T>(f: impl FnOnce(&str) -> Res<T>) -> Res<T> {
    let t = h::storage_start_transaction();
    match f(&t.tx_id) {
        Ok(x) if h::storage_commit_transaction(&t).ok => Ok(x),
        Ok(_) => Err("Commit uncertain"),
        Err(e) => {
            h::storage_rollback_transaction(&t);
            Err(e)
        }
    }
}
fn decode(row: &V) -> Res {
    serde_json::from_str(text(row, "data_json")).map_err(|_| "Invalid record")
}
fn get(table: &str, key: &str, t: Option<&str>) -> Res {
    if key.is_empty() || key.len() > 128 {
        return Err("Invalid ID");
    }
    let r = h::storage_get(&h::StorageGetRequest {
        table: table.into(),
        id: key.into(),
        tx_id: t.map(Into::into),
    });
    decode(&serde_json::from_str(&r.data_json.ok_or("Not found")?).map_err(|_| "Invalid row")?)
}
fn put(table: &str, v: &V, t: Option<&str>) -> Res<()> {
    let row = json!({"id":field(v,"id")?,"wallet":text(v,"wallet"),"parent":text(v,"parent"),"provider":text(v,"provider"),"data_json":v.to_string()});
    if !h::storage_set(&h::StorageSetRequest {
        table: table.into(),
        data_json: row.to_string(),
        tx_id: t.map(Into::into),
    })
    .ok
    {
        return Err("Storage failed");
    }
    Ok(())
}
fn change(table: &str, key: &str, f: impl FnOnce(&mut V) -> Res<()>) -> Res {
    tx(|t| {
        let mut v = get(table, key, Some(t))?;
        f(&mut v)?;
        put(table, &v, Some(t))?;
        Ok(v)
    })
}
fn rows(table: &str, filter: V, offset: u32) -> Res<Vec<V>> {
    let r = h::storage_get_paginated(&h::StoragePaginatedRequest {
        table: table.into(),
        filters_json: filter.to_string(),
        search: String::new(),
        search_fields: vec![],
        sort_by: "id".into(),
        descending: false,
        limit: 100,
        offset,
        tx_id: None,
    });
    let page: Vec<V> = serde_json::from_str(&r.rows_json).map_err(|_| "Invalid list")?;
    page.iter().map(decode).collect()
}
fn wallet_list() -> Vec<V> {
    h::list_user_wallets(&h::WalletsRequest { wallet_type: None })
        .wallets
        .into_iter()
        .map(|w| json!({"id":w.id,"name":w.name,"type":w.wallet_type,"ready":w.receiving_ready}))
        .collect()
}
fn owner_view(mut v: V) -> V {
    for k in [
        "pr",
        "secret",
        "access",
        "clientSecret",
        "oauth",
        "epoch",
        "k0",
        "k1",
        "k2",
        "k3",
        "k4",
        "privateKey",
        "password",
        "token",
        "otp",
        "challenge",
        "statusToken",
    ] {
        v.as_object_mut().unwrap().remove(k);
    }
    v
}
fn dashboard(v: V) -> Res {
    let offset = num(&v, "offset").min(1_000_000) as u32;
    let day = now() / 86400;
    let mut filter = json!({});
    if !text(&v, "wallet").is_empty() {
        filter["wallet"] = json!(field(&v, "wallet")?);
    }
    let entries: Vec<_> = rows(E, filter.clone(), offset)?
        .into_iter()
        .map(|mut card| {
            let spent = if num(&card, "day") == day {
                num(&card, "spentMsat")
            } else {
                0
            };
            card["todayMsat"] = json!(spent);
            card["remainingMsat"] = json!(cap(&card, "daily").saturating_sub(spent));
            card["writerReady"] = json!(card["k0"].is_string());
            owner_view(card)
        })
        .collect();
    if !text(&v, "card").is_empty() {
        let card = field(&v, "card")?;
        get(E, card, None)?;
        filter["parent"] = json!(card);
    }
    let mut orders = rows(O, filter, offset)?;
    // Page by immutable ID, then show newest first within each page.
    orders.sort_by_key(|row| std::cmp::Reverse(num(row, "created")));
    let orders: Vec<_> = orders.into_iter().map(owner_view).collect();
    Ok(json!({"entries":entries,"orders":orders,"wallets":wallet_list()}))
}
// Management request bodies can be audited before the guest executes.
// Accept key imports only in an owner-bound, one-use NIP-44 envelope.
fn discard_nonce(nonce: &str, t: &str) -> Res<()> {
    h::storage_delete(&h::StorageDeleteRequest {
        table: "challenges".into(),
        id: nonce.into(),
        tx_id: Some(t.into()),
    })
    .ok
    .then_some(())
    .ok_or("Import unavailable")
}
fn prepare_import() -> Res {
    let keys = lnbits::extension::nostr::generate_keypair();
    let nonce = id();
    let previous = rows("challenges", json!({}), 0)?;
    tx(|t| {
        for old in previous {
            discard_nonce(field(&old, "id")?, t)?;
        }
        put(
            "challenges",
            &json!({"id":nonce,"secret":keys.private_key,"expires":now()+60}),
            Some(t),
        )
    })?;
    Ok(json!({"nonce":nonce,"publicKey":keys.public_key}))
}
fn imported(v: &V) -> Res {
    use lnbits::extension::nostr;
    let nonce = field(v, "nonce")?;
    let request = tx(|t| {
        let request = get("challenges", nonce, Some(t))?;
        discard_nonce(nonce, t)?;
        Ok(request)
    })?;
    if num(&request, "expires") <= now() {
        return Err("Import expired");
    }
    let plaintext = nostr::nip44_decrypt(&nostr::DecryptInput {
        private_key: field(&request, "secret")?.into(),
        public_key: field(v, "sender")?.into(),
        ciphertext: text(v, "ciphertext").into(),
    })
    .plaintext;
    let data: V = serde_json::from_str(&plaintext).map_err(|_| "Invalid import")?;
    if data["nonce"] != nonce || data["action"] != "create" {
        return Err("Invalid import");
    }
    Ok(data)
}
fn manage(v: V) -> Res {
    if ["k0", "k1", "k2"].iter().any(|k| !text(&v, k).is_empty()) {
        return Err("Encrypt card keys before import");
    }
    let v = match text(&v, "action") {
        "prepare" => return prepare_import(),
        "import" => imported(&v)?,
        _ => v,
    };
    if text(&v, "description").len() > 2000 {
        return Err("Description too long");
    }
    if matches!(text(&v, "action"), "create" | "edit") && field(&v, "title")?.len() > 100 {
        return Err("Card name too long");
    }
    match text(&v, "action") {
        "create" => {
            let origin = field(&v, "origin")?;
            let url = url::Url::parse(origin).map_err(|_| "Invalid origin")?;
            if url.origin().ascii_serialization() != origin
                || !(url.scheme() == "https"
                    || url.scheme() == "http"
                        && matches!(url.host_str(), Some("localhost" | "127.0.0.1" | "[::1]")))
            {
                return Err("Use the LNbits HTTPS origin");
            }
            let wallet = text(&v, "wallet");
            if !wallet_list()
                .iter()
                .any(|w| w["id"] == wallet && w["type"] == "lightning")
            {
                return Err("Select an owned wallet");
            }
            let mut e = json!({"id":id(),"origin":origin,"title":field(&v,"title")?,"description":text(&v,"description"),"wallet":wallet,"active":true,"created":now()});
            configure(&mut e, &v)?;
            put(E, &e, None)?;
            Ok(owner_view(e))
        }
        "edit" => Ok(owner_view(change(E, field(&v, "id")?, |e| {
            e["title"] = json!(field(&v, "title")?);
            e["description"] = json!(text(&v, "description"));
            if e["retired"] == true {
                return Err("Retired");
            }
            limits(e, &v)?;
            e["epoch"] = json!(challenge());
            e["token"] = V::Null;
            Ok(())
        })?)),
        "toggle" => Ok(owner_view(change(E, field(&v, "id")?, |e| {
            if e["unprovisioned"] == true || e["retired"] == true || e["wipePending"] == true {
                return Err("Provision the card before enabling");
            }
            e["epoch"] = json!(challenge());
            e["token"] = V::Null;
            e["active"] = json!(e["active"] != true);
            Ok(())
        })?)),
        _ => admin(v),
    }
}
fn active(key: &str) -> Res {
    let e = get(E, key, None)?;
    if e["active"] != true {
        return Err("Disabled");
    }
    Ok(e)
}
fn public(e: &V) -> V {
    let mut out = json!({});
    for k in ["title", "description", "limit"] {
        if !e[k].is_null() {
            out[k] = e[k].clone()
        }
    }
    out
}
struct Port;
fn run(raw: String, f: fn(V) -> Res, lnurl: bool) -> String {
    let result = serde_json::from_str(&raw)
        .map_err(|_| "Invalid JSON")
        .and_then(f);
    let (status, body) = match result {
        Ok(x) => (200, x),
        Err(reason) if lnurl => (200, json!({"status":"ERROR","reason":reason})),
        Err(reason) => (400, json!({"detail":reason})),
    };
    json!({"status":status,"headers":{"cache-control":"private, no-store"},"body":body}).to_string()
}
impl Guest for Port {
    fn manage(s: String) -> String {
        run(s, manage, false)
    }
    fn dashboard(s: String) -> String {
        run(s, dashboard, false)
    }
    fn show(s: String) -> String {
        run(s, show, false)
    }
    fn submit(s: String) -> String {
        run(s, submit, false)
    }
    fn refund(s: String) -> String {
        run(s, refund, true)
    }
    fn receipt(s: String) -> String {
        run(s, receipt, false)
    }
    fn settle(s: String) -> String {
        run(s, settle, false)
    }
    fn redeem(s: String) -> String {
        run(s, redeem, true)
    }
    fn scan(s: String) -> String {
        run(s, scan, true)
    }
}
export!(Port);
#[test]
fn public_data_omits_keys() {
    let row = json!({"title":"shop","secret":"redact","k1":"redact","wallet":"redact","access":"redact","privateKey":"redact"});
    assert_eq!(public(&row), json!({"title":"shop"}));
}
#[test]
fn rejects_bad_amounts() {
    for x in [
        json!({"n":-1}),
        json!({"n":0}),
        json!({"n":"NaN"}),
        json!({"n":101}),
    ] {
        assert!(bounded(&x, "n", 100).is_err())
    }
    assert_eq!(bounded(&json!({"n":"100"}), "n", 100), Ok(100));
}

use soft_aes::aes::{aes_cmac, aes_dec_block};
fn bytes<const N: usize>(s: &str) -> Res<[u8; N]> {
    if s.len() != 2 * N || !s.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("Invalid hex length");
    }
    let mut result = [0; N];
    for (i, b) in result.iter_mut().enumerate() {
        *b = u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).map_err(|_| "Invalid hex")?
    }
    Ok(result)
}
fn new_key() -> String {
    bolt::random_secret_and_hash(bolt::RandomSecretAndHashRequest { length: 16 }).secret
}
// Decimal limits travel as strings. Never derive an authorization from a
// binary float or truncate a fraction smaller than one millisatoshi.
fn decimal_msat(value: &V) -> Res<u64> {
    let invalid = "Use 1 to 1000000000 sats, with up to three decimals";
    let msat = if let Some(sats) = value.as_u64() {
        sats.checked_mul(1000).ok_or(invalid)?
    } else {
        let digits = value.as_str().ok_or(invalid)?;
        let (whole, fraction) = match digits.split_once('.') {
            Some((_, "")) => return Err(invalid),
            Some(parts) => parts,
            None => (digits, ""),
        };
        if whole.is_empty()
            || whole.len() > 10
            || fraction.len() > 3
            || !whole
                .bytes()
                .chain(fraction.bytes())
                .all(|b| b.is_ascii_digit())
        {
            return Err(invalid);
        }
        let units: u64 = whole.parse().map_err(|_| invalid)?;
        let extra: u64 = format!("{fraction:0<3}").parse().map_err(|_| invalid)?;
        units * 1000 + extra
    };
    (1000..=1_000_000_000_000)
        .contains(&msat)
        .then_some(msat)
        .ok_or(invalid)
}
fn cap(card: &V, key: &str) -> u64 {
    // v0.1 stored integer satoshi fields. Invalid records fail closed.
    decimal_msat(&card[key]).unwrap_or_default()
}
fn limits(e: &mut V, v: &V) -> Res<()> {
    for name in ["limit", "daily"] {
        let msat = decimal_msat(&v[name])?;
        e[name] = if msat.is_multiple_of(1000) {
            json!(msat / 1000)
        } else {
            json!(format!("{}.{:03}", msat / 1000, msat % 1000))
        };
    }
    Ok(())
}
// v0.1 accepted a plus sign in place of a leading zero of a hex byte.
// Keep such historical UIDs reserved, including those of retired cards.
fn legacy_uid_exists(uid: &str) -> Res<bool> {
    let aliases = h::storage_get_paginated(&h::StoragePaginatedRequest {
        table: E.into(),
        filters_json: "{}".into(),
        search: "+".into(),
        search_fields: vec!["provider".into()],
        sort_by: "id".into(),
        descending: false,
        limit: 100,
        offset: 0,
        tx_id: None,
    });
    let items: Vec<V> = serde_json::from_str(&aliases.rows_json).map_err(|_| "Invalid list")?;
    if aliases.total > items.len() as u64 {
        return Err("Review legacy card identifiers before creating more cards");
    }
    Ok(items
        .iter()
        .any(|r| text(r, "provider").replace('+', "0") == uid))
}
fn configure(e: &mut V, v: &V) -> Res<()> {
    let uid = field(v, "uid")?.to_uppercase();
    bytes::<7>(&uid)?;
    if !rows(E, json!({"provider":uid}), 0)?.is_empty() || legacy_uid_exists(&uid)? {
        return Err("UID already registered");
    }
    e["uid"] = json!(uid);
    e["provider"] = json!(uid);
    e["epoch"] = json!(challenge());
    let generated = ["k0", "k1", "k2"].iter().all(|k| text(v, k).is_empty());
    if generated {
        for k in ["k0", "k1", "k2"] {
            e[k] = json!(new_key());
        }
        e["active"] = json!(false);
        e["unprovisioned"] = json!(true);
    } else {
        let a = bytes::<16>(field(v, "k1")?)?;
        let b = bytes::<16>(field(v, "k2")?)?;
        if a == b || a == [0; 16] || b == [0; 16] {
            return Err("Use independent personalized keys");
        }
        if !text(v, "k0").is_empty() {
            let c = bytes::<16>(field(v, "k0")?)?;
            if c == a || c == b || c == [0; 16] {
                return Err("Use an independent management key");
            }
            e["k0"] = v["k0"].clone();
        }
        e["k1"] = v["k1"].clone();
        e["k2"] = v["k2"].clone();
    }
    let counter = if v["counter"].is_null() {
        0
    } else {
        v["counter"]
            .as_u64()
            .filter(|n| *n <= 0xffffff)
            .ok_or("Invalid counter")?
    };
    e["counter"] = json!(counter);
    limits(e, v)
}
// Only an authenticated owner can issue and consume a UID-bound authorization.
// The token travels in the POST body, never in the card URL.
fn provision(v: &V) -> Res {
    let key = field(v, "id")?;
    let token = field(v, "token")?;
    let wipe = v["wipe"] == true;
    let upper = writer_format(v)?;
    let uid = if upper {
        field(v, "UID")?
    } else {
        field(v, "uid")?
    };
    if v.get(if upper { "uid" } else { "UID" }).is_some() {
        return Err("Ambiguous UID");
    }
    tx(|t| {
        let mut row = get(E, key, Some(t))?;
        if row["active"] != false
            || row["token"] != token
            || num(&row, "until") <= now()
            || row["uid"] != uid.to_uppercase()
            || row["retired"] == true
            || (row["upper"] == true) != upper
            || row["wipe"] != wipe
        {
            return Err("Invalid or expired authorization");
        }
        let base = format!(
            "lnurlw://{}/api/v1/ext/tapcards/scan/{}",
            field(&row, "origin")?
                .split_once("://")
                .ok_or("Invalid origin")?
                .1,
            key
        );
        let mut payload = writer_payload(&row, &base, upper)?;
        row["token"] = V::Null;
        row["epoch"] = json!(challenge());
        row["unprovisioned"] = json!(false);
        if wipe {
            // Recoverable with fresh authorization until the writer confirms success.
            payload["action"] = json!("wipe");
            row["wipePending"] = json!(true);
        }
        put(E, &row, Some(t))?;
        Ok(payload)
    })
}
fn writer_format(v: &V) -> Res<bool> {
    match v.get("format").and_then(V::as_str) {
        None if v.get("format").is_none() => Ok(false),
        Some("standard") => Ok(false),
        Some("uid-post") => Ok(true),
        _ => Err("Invalid writer format"),
    }
}
// Match both Boltcard writer response shapes. Only the authenticated,
// single-use provisioning operation may return these private fields.
fn writer_payload(row: &V, base: &str, upper: bool) -> Res {
    let k0 = field(row, "k0")?;
    let k1 = field(row, "k1")?;
    let k2 = field(row, "k2")?;
    if upper {
        let url = base.replacen("lnurlw://", "LNURLW://", 1);
        Ok(
            json!({"PROTOCOL_NAME":"NEW_BOLT_CARD_RESPONSE","PROTOCOL_VERSION":"1","ID":"1",
            "CARD_NAME":row["title"],"LNURLW_BASE":url,"LNURLW":url,
            "K0":k0,"K1":k1,"K2":k2,"K3":k1,"K4":k2}),
        )
    } else {
        Ok(
            json!({"protocol_name":"new_bolt_card_response","protocol_version":"1","id":"1",
            "card_name":row["title"],"lnurlw_base":base,"uid":row["uid"],
            "k0":k0,"k1":k1,"k2":k2,"k3":k1,"k4":k2}),
        )
    }
}
fn admin(v: V) -> Res {
    let key = field(&v, "id")?;
    match text(&v, "action") {
        "authorize" => {
            let token = challenge();
            change(E, key, |row| {
                if row["active"] != false
                    || row["retired"] == true
                    || !row["k0"].is_string()
                    || (row["wipePending"] == true && v["wipe"] != true)
                {
                    return Err("Pause a card with a management key first");
                }
                row["upper"] = json!(writer_format(&v)?);
                row["token"] = json!(token);
                row["until"] = json!(now() + 120);
                row["wipe"] = json!(v["wipe"] == true);
                Ok(())
            })?;
            Ok(json!({"token":token}))
        }
        "provision" => provision(&v),
        "reconcile" => reconcile(key, &v),
        "refresh" => refresh_invoice(key),
        "find" => find_invoice(key, &v),
        "recover" => {
            bind_incoming(key, field(&v, "hash")?)?;
            receipt(json!({"id":key}))
        }
        "rotate" => Ok(owner_view(change(E, key, |row| {
            if row["active"] != false || row["wipePending"] != true || row["retired"] == true {
                return Err("Confirm a pending wipe first");
            }
            for k in ["k0", "k1", "k2"] {
                row[k] = json!(new_key());
            }
            row["epoch"] = json!(challenge());
            row["counter"] = json!(0);
            row["token"] = V::Null;
            row["wipePending"] = json!(false);
            row["unprovisioned"] = json!(true);
            Ok(())
        })?)),
        "retire" => Ok(owner_view(change(E, key, |row| {
            if row["active"] != false {
                return Err("Pause before retiring");
            }
            for k in ["k0", "k1", "k2", "token", "epoch"] {
                row[k] = V::Null;
            }
            row["wipePending"] = json!(false);
            row["retired"] = json!(true);
            Ok(())
        })?)),
        _ => Err("Unknown action"),
    }
}
fn authenticate(e: &V, v: &V) -> Res<u64> {
    let b = aes_dec_block(
        &bytes::<16>(field(v, "p")?)?,
        &bytes::<16>(field(e, "k1")?)?,
    )
    .map_err(|_| "Invalid tap")?;
    let mut seed = [0u8; 16];
    seed[..6].copy_from_slice(&[0x3c, 0xc3, 0, 1, 0, 0x80]);
    seed[6..].copy_from_slice(&b[1..11]);
    let key = aes_cmac(&seed, &bytes::<16>(field(e, "k2")?)?).map_err(|_| "Invalid tap")?;
    let mac = aes_cmac(&[], &key).map_err(|_| "Invalid tap")?;
    let provided = bytes::<8>(field(v, "c")?)?;
    let diff = provided
        .iter()
        .enumerate()
        .fold(0u8, |d, (i, m)| d | (mac[2 * i + 1] ^ m));
    let count = u32::from_le_bytes([b[8], b[9], b[10], 0]) as u64;
    if diff != 0
        || b[0] != 0xc7
        || b[1..8] != bytes::<7>(field(e, "uid")?)?
        || count <= num(e, "counter")
    {
        return Err("Invalid or repeated tap");
    }
    Ok(count)
}
fn allowance(e: &V, day: u64) -> u64 {
    let spent = if num(e, "day") == day {
        num(e, "spentMsat")
    } else {
        0
    };
    cap(e, "limit").min(cap(e, "daily").saturating_sub(spent))
}
fn scan(v: V) -> Res {
    let key = field(&v, "id")?;
    let e = active(key)?;
    let count = authenticate(&e, &v)?;
    let k = challenge();
    let token = challenge();
    let time = now();
    tx(|t| {
        let mut current = get(E, key, Some(t))?;
        if current != e {
            return Err("Tap changed");
        }
        current["counter"] = json!(count);
        let available = allowance(&current, time / 86400);
        let o = json!({"id":k,"previousCounter":e["counter"],"challenge":token,"kind":"withdrawal","parent":key,"wallet":current["wallet"],"epoch":current["epoch"],"status":if available<1000{"limited"}else{"unclaimed"},"available":available,"counter":count,"created":time});
        put(E, &current, Some(t))?;
        put(O, &o, Some(t))
    })?;
    withdraw(json!({"id":k}))
}
fn debit(e: &mut V, o: &V, amount: u64) -> Res<String> {
    let time = now();
    let day = time / 86400;
    if time >= num(o, "created") + 120
        || o["epoch"] != e["epoch"]
        || o["counter"] != e["counter"]
        || amount > num(o, "available")
        || amount > allowance(e, day)
    {
        return Err("Expired or over limit");
    }
    if num(e, "day") != day {
        e["day"] = json!(day);
        e["spentMsat"] = json!(0)
    }
    e["spentMsat"] = json!(num(e, "spentMsat") + amount);
    Ok(field(e, "wallet")?.into())
}
#[test]
fn caps_each_tap_and_resets_utc() {
    let e = json!({"limit":100,"daily":200,"day":3,"spentMsat":185125});
    assert_eq!(allowance(&e, 3), 14875);
    assert_eq!(allowance(&e, 4), 100000)
}

use lnbits::extension::utils_lightning as bolt;
fn challenge() -> String {
    bolt::random_secret_and_hash(bolt::RandomSecretAndHashRequest { length: 32 }).secret
}
fn withdraw(v: V) -> Res {
    let k = field(&v, "id")?;
    let o = get(O, k, None)?;
    let e = active(field(&o, "parent")?)?;
    if o["status"] != "unclaimed" || num(&o, "available") == 0 {
        return Err("Unavailable");
    }
    let pay_link = format!(
        "lnurlp://{}/api/v1/ext/tapcards/refund/{k}",
        field(&e, "origin")?.split_once("://").ok_or("Origin")?.1
    );
    let max = bounded(&o, "available", 1_000_000_000_000)?;
    Ok(
        json!({"tag":"withdrawRequest","callback":format!("{}/api/v1/ext/{APP}/redeem/{k}",text(&e,"origin")),"k1":field(&o,"challenge")?,"maxWithdrawable":max,"minWithdrawable":1000,"payLink":pay_link,"defaultDescription":e["title"]}),
    )
}
fn check_claim(o: &V, token: &str) -> Res<()> {
    if o["status"] != "unclaimed" || token.is_empty() || token != text(o, "challenge") {
        return Err("Invalid or used claim");
    }
    Ok(())
}
fn redeem(v: V) -> Res {
    let k = field(&v, "id")?;
    let token = field(&v, "k1")?;
    check_claim(&get(O, k, None)?, token)?;
    let request = field(&v, "pr")?.to_owned();
    let invoice = bolt::decode_invoice(&bolt::Invoice {
        bolt11: request.clone(),
    });
    if !invoice.valid || invoice.expires_at.unwrap_or_default() <= now() {
        return Err("Invalid or expired invoice");
    }
    let msat = invoice
        .amount_msat
        .filter(|n| (1000..=1_000_000_000_000).contains(n))
        .ok_or("Invalid amount")?;
    let hash = invoice.payment_hash.ok_or("Missing payment hash")?;
    let wallet = tx(|t| {
        let mut o = get(O, k, Some(t))?;
        check_claim(&o, token)?;
        let mut e = get(E, field(&o, "parent")?, Some(t))?;
        if e["active"] != true {
            return Err("Disabled");
        }
        if by_provider(&hash, Some(t))?.is_some() {
            return Err("Invoice already attempted");
        }
        let wallet = debit(&mut e, &o, msat)?;
        o["started"] = json!(now());
        o["status"] = json!("reserved");
        o["outgoing"] = json!(hash);
        o["provider"] = json!(hash);
        o["day"] = e["day"].clone();
        o["claimedMsat"] = json!(msat);
        put(E, &e, Some(t))?;
        put(O, &o, Some(t))?;
        Ok(wallet)
    })?;
    let response = h::pay_invoice(&h::PayInvoiceRequest {
        wallet_id: wallet.clone(),
        payment_request: request,
        // The API ceiling is expressed in whole sats. The signed, fixed
        // invoice and exact msat reservation above determine the payout.
        max_sat: Some(msat.div_ceil(1000)),
        description: APP.into(),
        extra: vec![],
    });
    if response.amount_msat != msat || response.payment_hash.as_deref() != Some(&hash) {
        return Err("Payout uncertain. Do not retry.");
    }
    let reference = response.checking_id.filter(|s| !s.is_empty());
    let state = outcome(
        response.status.as_deref(),
        response.pending,
        response.success,
        reference.is_some(),
    );
    if !response.ok && state == "claimed" {
        return Err("Payout uncertain. Do not retry.");
    }
    finish(k, &hash, reference, state)?;
    match state {
        "claimed" => Ok(json!({"status":"OK"})),
        "failed" => Err("Payout failed. Use a new tap and a fresh invoice."),
        _ => Err("Check payout status with operator. Do not retry."),
    }
}
#[test]
fn cannot_reuse_claim() {
    let mut o = json!({"status":"unclaimed","challenge":"x"});
    assert!(check_claim(&o, "x").is_ok());
    assert!(check_claim(&o, "y").is_err());
    o["status"] = json!("reserved");
    assert!(check_claim(&o, "x").is_err())
}

fn show(v: V) -> Res {
    Ok(public(&active(field(&v, "id")?)?))
}
fn finish(key: &str, hash: &str, checking: Option<String>, state: &str) -> Res {
    tx(|t| {
        let mut o = get(O, key, Some(t))?;
        if o["status"] != "reserved" || o["outgoing"] != hash {
            return Err("Payout changed");
        }
        if state == "failed" {
            let mut e = get(E, field(&o, "parent")?, Some(t))?;
            if e["day"] == o["day"] {
                e["spentMsat"] = json!(
                    num(&e, "spentMsat")
                        .checked_sub(num(&o, "claimedMsat"))
                        .ok_or("Invalid daily allowance")?
                );
                put(E, &e, Some(t))?;
            }
        }
        o["checking"] = json!(checking);
        o["status"] = json!(state);
        o["updated"] = json!(now());
        put(O, &o, Some(t))?;
        Ok(json!({"status":state}))
    })
}
fn outcome(status: Option<&str>, pending: bool, success: bool, reference: bool) -> &'static str {
    match (status, pending, success, reference) {
        (Some("success"), false, true, _) => "claimed",
        (Some("failed"), false, false, true) => "failed",
        _ => "reserved",
    }
}
fn debit_status(o: &V, v: &V) -> Res<(Option<String>, Option<String>)> {
    let hash = field(o, "outgoing")?;
    let start = num(o, "started");
    let history = h::list_payments(&h::ListPaymentsRequest {
        wallet_id: field(o, "wallet")?.into(),
        limit: Some(100),
        cursor: v["cursor"].as_str().map(Into::into),
        from: Some(start.saturating_sub(1) as u32),
        to: None,
        direction: Some("outgoing".into()),
        tag: Some(APP.into()),
        status: None,
    });
    let matching = history.items.into_iter().find(|p| {
        p.payment_hash == hash
            && p.amount_msat == -(num(o, "claimedMsat") as i64)
            && p.tag.as_deref() == Some(APP)
            && u64::from(p.timestamp) >= start
    });
    Ok((matching.map(|p| p.status), history.next_cursor))
}
fn reconcile(key: &str, v: &V) -> Res {
    let o = get(O, key, None)?;
    if o["status"] != "reserved" {
        return Err("No unresolved payout");
    }
    let hash = field(&o, "outgoing")?;
    // Refresh only exposes an absolute amount. If a checking ID was lost,
    // require a tagged debit from this wallet before resolving the reservation.
    let known = !text(&o, "checking").is_empty();
    if !known {
        let (debit, next) = debit_status(&o, v)?;
        match debit.as_deref() {
            Some("success") => return finish(key, hash, None, "claimed"),
            Some("failed") => return finish(key, hash, None, "failed"),
            Some(_) => {}
            None if next.is_some() => return Ok(json!({"cursor":next})),
            None => {
                return Err(
                    "No matching outgoing payment. Leave the allowance reserved and check the wallet",
                );
            }
        }
    }
    let checking = field(&o, "checking").unwrap_or(hash);
    let status = h::refresh_payment(&h::RefreshPaymentRequest {
        wallet_id: field(&o, "wallet")?.into(),
        checking_id: checking.into(),
    });
    if status.payment_hash != hash
        || status.amount_msat != num(&o, "claimedMsat")
        || (known && status.checking_id != checking)
    {
        return Err("Payment mismatch");
    }
    if !known {
        // The absolute refresh amount cannot establish direction. Re-read
        // tagged outgoing history in this invocation before releasing funds.
        let state = outcome(
            Some(&status.status),
            status.pending,
            status.success,
            !status.checking_id.is_empty(),
        );
        let (debit, _) = debit_status(&o, v)?;
        if state == "reserved" || debit.as_deref() != Some(&status.status) {
            return Err("No final matching debit. Keep the reservation and reconcile again");
        }
        return finish(key, hash, None, state);
    }
    let state = outcome(Some(&status.status), status.pending, status.success, known);
    if state == "reserved" {
        return Err("Outcome uncertain. Do not retry.");
    }
    finish(key, hash, Some(status.checking_id), state)
}
fn metadata(label: &str) -> String {
    json!([["text/plain", label]]).to_string()
}
fn refund(v: V) -> Res {
    let key = field(&v, "id")?;
    let hit = get(O, key, None)?;
    if hit["kind"] != "withdrawal" {
        return Err("Unknown tap");
    }
    let e = active(field(&hit, "parent")?)?;
    // The core invoice creator accepts whole sats. Do not advertise a
    // fractional maximum that cannot be issued.
    let max = (cap(&e, "limit") / 1000) * 1000;
    if v["amount"].is_null() {
        return Ok(
            json!({"tag":"payRequest","minSendable":1000,"maxSendable":max,"metadata":metadata("Refund"),
            "callback":format!("{}/api/v1/ext/tapcards/refund/{key}",field(&e,"origin")?)}),
        );
    }
    let amount = bounded(&v, "amount", max)?;
    if !amount.is_multiple_of(1000) {
        return Err("Use whole satoshis");
    }
    invoice(&e, amount / 1000, Some(key), "")
}
fn by_provider(provider: &str, t: Option<&str>) -> Res<Option<V>> {
    let rows = h::storage_get_paginated(&h::StoragePaginatedRequest {
        table: O.into(),
        filters_json: json!({"provider":provider}).to_string(),
        search: String::new(),
        search_fields: vec![],
        sort_by: "id".into(),
        descending: false,
        limit: 1,
        offset: 0,
        tx_id: t.map(Into::into),
    });
    let items: Vec<V> = serde_json::from_str(&rows.rows_json).map_err(|_| "Invalid list")?;
    items.first().map(decode).transpose()
}
fn submit(v: V) -> Res {
    let e = active(field(&v, "id")?)?;
    let attempt = field(&v, "attempt")?;
    bytes::<16>(attempt)?;
    let provider = format!("topup-{}", attempt.to_lowercase());
    if let Some(o) = by_provider(&provider, None)? {
        if o["parent"] != e["id"]
            || o["kind"] != "top-up"
            || (v["recoverOnly"] != true && num(&v, "sats") != num(&o, "msat") / 1000)
        {
            return Err("Checkout attempt is already in use");
        }
        return Ok(json!({"id":o["id"],"status":o["status"],"pr":o["pr"]}));
    }
    if v["recoverOnly"] == true {
        return Ok(json!({}));
    }
    invoice(
        &e,
        bounded(&v, "sats", cap(&e, "limit") / 1000)?,
        None,
        &provider,
    )
}
fn invoice(e: &V, amount: u64, hit: Option<&str>, provider: &str) -> Res {
    let key = challenge();
    let kind = if hit.is_some() { "refund" } else { "top-up" };
    // The invoice memo may travel beyond the wallet. Keep the receipt ID private.
    let memo_ref = id();
    let order = json!({"id":key,"memoRef":memo_ref,"wallet":e["wallet"],"parent":e["id"],"kind":kind,"hit":hit,"provider":provider,"msat":amount*1000,"created":now(),"status":"issuing"});
    tx(|t| {
        if !provider.is_empty() && by_provider(provider, Some(t))?.is_some() {
            return Err("Checkout already started. Refresh to recover");
        }
        put(O, &order, Some(t))
    })?;
    let inv = h::create_invoice_public(&h::InvoicePublicRequest {
        source_id: key.clone(),
        amount: amount as f64,
        currency: "sat".into(),
        memo: format!("{} · {kind} · {memo_ref}", field(e, "title")?),
        extra: vec![],
        description_hash: None,
        unhashed_description: hit.map(|_| {
            metadata("Refund")
                .as_bytes()
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect()
        }),
    });
    if inv.payment_hash.is_empty() || inv.payment_request.is_empty() {
        return Err("Incomplete invoice");
    }
    change(O, &key, |o| {
        if o["status"] != "issuing" {
            return Err("Invoice changed");
        }
        o["pr"] = json!(inv.payment_request);
        o["hash"] = json!(inv.payment_hash);
        o["status"] = json!("pending");
        Ok(())
    })?;
    if hit.is_some() {
        return Ok(
            json!({"id":key,"pr":inv.payment_request,"routes":[],"successAction":{"tag":"message","message":"Payment received"}}),
        );
    }
    Ok(json!({"id":key,"status":"pending","pr":inv.payment_request}))
}
// A lost invoice result can be located by its memo. Never trust the memo
// alone. bind_incoming checks the core-created owner/wallet/source binding.
fn find_invoice(key: &str, v: &V) -> Res {
    let row = get(O, key, None)?;
    if row["status"] != "issuing" || !matches!(text(&row, "kind"), "top-up" | "refund") {
        return Err("Not awaiting invoice recovery");
    }
    let memo_ref = field(&row, "memoRef")
        .map_err(|_| "Enter the original payment hash from wallet history")?;
    let history = h::list_payments(&h::ListPaymentsRequest {
        wallet_id: field(&row, "wallet")?.into(),
        limit: Some(100),
        cursor: v["cursor"].as_str().map(Into::into),
        from: Some(num(&row, "created").saturating_sub(1) as u32),
        to: None,
        direction: Some("incoming".into()),
        tag: Some(APP.into()),
        status: None,
    });
    let suffix = format!(" · {memo_ref}");
    if let Some(item) = history.items.iter().find(|item| {
        item.tag.as_deref() == Some(APP)
            && item.amount_msat == num(&row, "msat") as i64
            && item
                .memo
                .as_deref()
                .is_some_and(|memo| memo.ends_with(&suffix))
    }) {
        bind_incoming(key, &item.payment_hash)?;
        return receipt(json!({"id":key}));
    }
    if let Some(cursor) = history.next_cursor {
        return Ok(json!({"cursor":cursor}));
    }
    Err("No matching invoice memo. Check wallet history for the original payment hash")
}
fn refresh_invoice(key: &str) -> Res {
    let row = get(O, key, None)?;
    if !matches!(text(&row, "status"), "pending" | "failed")
        || !matches!(text(&row, "kind"), "top-up" | "refund")
    {
        return Err("Not an outstanding invoice");
    }
    let hash = field(&row, "hash")?;
    let result = h::refresh_payment(&h::RefreshPaymentRequest {
        wallet_id: field(&row, "wallet")?.into(),
        checking_id: hash.into(),
    });
    if result.payment_hash != hash || result.amount_msat != num(&row, "msat") {
        return Err("Invoice mismatch");
    }
    // Read the original incoming binding again after the refresh.
    receipt(json!({"id":key}))
}
fn bind_incoming(key: &str, hash: &str) -> Res {
    let o = get(O, key, None)?;
    if o["status"] != "issuing" || !matches!(text(&o, "kind"), "top-up" | "refund") {
        return Err("Not awaiting invoice recovery");
    }
    bytes::<32>(hash)?;
    // The host checks ownership and source binding, including extension and wallet.
    let status = h::invoice_status(&h::InvoiceStatusRequest {
        payment_hash: hash.into(),
        source_id: key.into(),
    });
    if i128::from(status.amount_msat) != i128::from(num(&o, "msat")) {
        return Err("Invoice amount mismatch");
    }
    change(O, key, |row| {
        if *row != o {
            return Err("Invoice changed");
        }
        row["hash"] = json!(hash);
        row["status"] = json!("pending");
        Ok(())
    })
}
fn mark_paid(key: &str) -> Res {
    change(O, key, |o| {
        if matches!(text(o, "status"), "pending" | "failed")
            && matches!(text(o, "kind"), "top-up" | "refund")
        {
            o["status"] = json!("settled");
            o["settled"] = json!(now());
        }
        Ok(())
    })
}
fn settle(event: V) -> Res {
    let key = field(&event["extra"], "source_id")?;
    let mut o = get(O, key, None)?;
    if o["status"] == "issuing" {
        o = bind_incoming(key, field(&event, "paymentHash")?)?;
    }
    if !matches(&o, &event) {
        return Err("Payment mismatch");
    }
    mark_paid(key)?;
    Ok(json!({"ok":true}))
}
fn receipt(v: V) -> Res {
    let key = field(&v, "id")?;
    let mut o = get(O, key, None)?;
    if !matches!(text(&o, "kind"), "top-up" | "refund") {
        return Err("Invalid receipt");
    }
    if matches!(text(&o, "status"), "pending" | "failed") {
        let s = h::invoice_status(&h::InvoiceStatusRequest {
            payment_hash: field(&o, "hash")?.into(),
            source_id: key.into(),
        });
        if i128::from(s.amount_msat) != i128::from(num(&o, "msat")) {
            return Err("Invoice amount mismatch");
        }
        if s.paid && !s.pending && !s.failed {
            o = mark_paid(key)?
        } else if o["status"] == "pending" && s.failed && !s.pending && !s.paid {
            o = change(O, key, |r| {
                if r["status"] == "pending" {
                    r["status"] = json!("failed")
                }
                Ok(())
            })?;
        }
    }
    Ok(json!({"status":o["status"],"sats":num(&o,"msat")/1000,"pr":o["pr"]}))
}
#[test]
fn ambiguous_payout_does_not_restore_allowance() {
    assert_eq!(outcome(None, false, false, false), "reserved");
    assert_eq!(outcome(Some("failed"), false, false, false), "reserved");
    assert_eq!(outcome(Some("failed"), true, false, true), "reserved");
    assert_eq!(outcome(Some("failed"), false, false, true), "failed");
    assert_eq!(outcome(Some("success"), false, true, true), "claimed");
}
#[test]
fn simulated_sun_requires_matching_uid_mac_and_advancing_counter() {
    let mut e =
        json!({"uid":"01020304050607","k1":"22".repeat(16),"k2":"11".repeat(16),"counter":0});
    let v = json!({"p":"dfa30b30ac5fbbb74850c14809871006","c":"d407f0c09084a884"});
    let count = authenticate(&e, &v).unwrap();
    let mut bad = v.clone();
    bad["c"] = json!("d407f0c09084a885");
    assert!(authenticate(&e, &bad).is_err());
    e["counter"] = json!(count);
    assert!(authenticate(&e, &v).is_err());
    e["counter"] = json!(0);
    e["uid"] = json!("11020304050607");
    assert!(authenticate(&e, &v).is_err());
}
fn matches(o: &V, event: &V) -> bool {
    event["status"] == "success"
        && event["pending"] == false
        && event["extension"] == APP
        && event["walletId"] == o["wallet"]
        && event["paymentHash"] == o["hash"]
        && event["amount"] == o["msat"]
        && event["extra"]["source_id"] == o["id"]
        && num(o, "msat") > 0
        && !text(o, "hash").is_empty()
}

#[test]
fn exact_millisatoshi_limits_and_remaining_allowance() {
    let mut card = json!({"day":123,"spentMsat":9999});
    limits(&mut card, &json!({"limit":"10.005","daily":"20.003"})).unwrap();
    assert_eq!(allowance(&card, 123), 10004);
    assert_eq!(allowance(&card, 124), 10005);
    assert_eq!(
        decimal_msat(&json!("1000000000.000")),
        Ok(1_000_000_000_000)
    );
    assert_eq!(decimal_msat(&json!("1.1")), Ok(1100));
    for n in [
        json!("1.0001"),
        json!(1.125),
        json!("1e3"),
        json!("1000000000.001"),
        json!("-1"),
        json!("1."),
        json!("0.999"),
    ] {
        assert!(decimal_msat(&n).is_err());
    }
}

#[test]
fn private_writer_fields_do_not_reach_owner_history() {
    let card = json!({"k0":"private","k1":"private","k2":"private","k3":"private","k4":"private",
        "token":"private","epoch":"private","challenge":"private"});
    assert!(!owner_view(card).to_string().contains("private"));
    assert!(writer_format(&json!({"format":"unknown"})).is_err());
}

#[test]
fn rejects_non_hex_aliases() {
    assert!(bytes::<7>("+1020304050607").is_err());
    assert!(bytes::<8>("+102030405060708").is_err());
    assert!(bytes::<16>(&"+1".repeat(16)).is_err());
}
