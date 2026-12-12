"""清样留白签：批次、签发单与印次的存储和流程。

签发单是某一版清样的不可变快照，单据上的已核数、待查 DOI、退回 DOI
都按出单那一刻的清样计算，并记录该版清样的 digest。交印时若清样已变，
凭 digest 判定签章过期并返回冲突，旧版单据保留，且不新增印次。
"""

import uuid

from app import journal
from app.domain import proof
from app.errors import BusinessError, Conflict, Missing
from app.jsoncodec import digest, dump, integer, load, object_value, text


def _batch_row(db, batch_id):
    row = db.execute("SELECT * FROM proof_batches WHERE batch_id=?", (batch_id,)).fetchone()
    if row is None:
        raise Missing("Proof batch does not exist")
    return row


def _current_version(db, batch_id):
    _batch_row(db, batch_id)
    row = db.execute("SELECT COALESCE(MAX(version),0) AS v FROM proof_slips WHERE batch_id=?",
                     (batch_id,)).fetchone()
    return row["v"]


def _load_slips(db, batch_id, version=None):
    if version is None:
        version = _current_version(db, batch_id)
    integer(version, "version", 1)
    rows = db.execute(
        "SELECT doi,sequence,registered,volume_arrived FROM proof_slips "
        "WHERE batch_id=? AND version=? ORDER BY sequence", (batch_id, version)).fetchall()
    if not rows:
        raise Missing("Proof batch version does not exist")
    return [{"doi": row["doi"], "sequence": row["sequence"],
             "registered": bool(row["registered"]), "volume_arrived": bool(row["volume_arrived"])}
            for row in rows], version


def _proof_digest(slips):
    return digest([[slip["doi"], slip["registered"], slip["volume_arrived"]] for slip in slips])


def _slip_view(slip):
    return {**slip, "status": proof.verify_slip(slip["registered"], slip["volume_arrived"])}


def get_batch(db, batch_id):
    row = _batch_row(db, batch_id)
    slips, version = _load_slips(db, batch_id)
    summary = proof.summarize([_slip_view(slip) for slip in slips])
    return {"batch_id": row["batch_id"], "version": version,
            "proof_digest": _proof_digest(slips), "slips": [_slip_view(slip) for slip in slips],
            **summary}


def create_batch(db, actor, payload):
    payload = object_value(payload, "proof batch")
    batch_id = text(payload.get("batch_id"), "batch_id", 80)
    if db.execute("SELECT 1 FROM proof_batches WHERE batch_id=?", (batch_id,)).fetchone():
        raise Conflict("Proof batch already exists")
    slips = proof.build_batch(payload.get("slips"))
    proof_digest = digest([[slip["doi"], slip["registered"], slip["volume_arrived"]] for slip in slips])
    db.execute("INSERT INTO proof_batches(batch_id,version,proof_digest) VALUES (:batch_id,1,:digest)",
               {"batch_id": batch_id, "digest": proof_digest})
    db.executemany(
        "INSERT INTO proof_slips(batch_id,doi,sequence,registered,volume_arrived,version) "
        "VALUES (?,?,?,?,?,1)",
        [(batch_id, slip["doi"], slip["sequence"], slip["registered"], slip["volume_arrived"])
         for slip in slips])
    result = get_batch(db, batch_id)
    journal.append(db, actor.name, "proof_batch", None,
                   {"batch_id": batch_id, "total": result["total"], "proof_digest": proof_digest})
    return result


def arrive_volume(db, actor, batch_id, doi):
    """一份公报到馆：对应缺卷签补卷后能查到出处，清样升一版并退回改字。"""
    _batch_row(db, batch_id)
    doi = proof.clean_doi(text(doi, "doi", 120))
    current, version = _load_slips(db, batch_id)
    target = next((slip for slip in current if slip["doi"] == doi), None)
    if target is None:
        raise Missing("DOI is not part of this proof batch")
    if not target["registered"]:
        raise BusinessError("unregistered DOI has no bulletin volume to arrive")
    if target["volume_arrived"]:
        raise Conflict("Bulletin volume already arrived")
    next_version = version + 1
    updated = [{**slip, "volume_arrived": True} if slip["doi"] == doi else slip for slip in current]
    db.executemany(
        "INSERT INTO proof_slips(batch_id,doi,sequence,registered,volume_arrived,version) "
        "VALUES (?,?,?,?,?,?)",
        [(batch_id, slip["doi"], slip["sequence"], slip["registered"], slip["volume_arrived"], next_version)
         for slip in updated])
    proof_digest = _proof_digest(updated)
    db.execute("UPDATE proof_batches SET version=?, proof_digest=? WHERE batch_id=?",
               (next_version, proof_digest, batch_id))
    journal.append(db, actor.name, "proof_volume_arrived", None,
                   {"batch_id": batch_id, "doi": doi, "version": next_version,
                    "proof_digest": proof_digest})
    return get_batch(db, batch_id)


def issue_sheet(db, actor, payload):
    """按当前版清样签发一张签发单（不可变），数字与 DOI 绑定该版 digest。"""
    payload = object_value(payload, "sign-off sheet")
    batch_id = text(payload.get("batch_id"), "batch_id", 80)
    opinion = proof.opinion_text(payload.get("print_opinion"))
    slips, version = _load_slips(db, batch_id)
    views = [_slip_view(slip) for slip in slips]
    summary = proof.summarize(views)
    proof_digest = _proof_digest(slips)
    sheet_id = "sheet-" + uuid.uuid4().hex
    db.execute(
        "INSERT INTO proof_sheets(sheet_id,batch_id,version,proof_digest,print_opinion,"
        "verified_count,pending_dois,returned_dois,total) VALUES (?,?,?,?,?,?,?,?,?)",
        (sheet_id, batch_id, version, proof_digest, opinion, summary["verified_count"],
         dump(summary["pending_dois"]), dump(summary["returned_dois"]), summary["total"]))
    sheet = get_sheet(db, sheet_id)
    journal.append(db, actor.name, "proof_sheet", None,
                   {"sheet_id": sheet_id, "batch_id": batch_id, "version": version,
                    "proof_digest": proof_digest, "print_opinion": opinion})
    return sheet


def get_sheet(db, sheet_id):
    row = db.execute("SELECT * FROM proof_sheets WHERE sheet_id=?", (sheet_id,)).fetchone()
    if row is None:
        raise Missing("Sign-off sheet does not exist")
    return {"sheet_id": row["sheet_id"], "batch_id": row["batch_id"], "version": row["version"],
            "proof_digest": row["proof_digest"], "print_opinion": row["print_opinion"],
            "verified_count": row["verified_count"], "pending_dois": load(row["pending_dois"]),
            "returned_dois": load(row["returned_dois"]), "total": row["total"],
            "stale": row["proof_digest"] != _batch_row(db, row["batch_id"])["proof_digest"]}


def submit_print(db, actor, sheet_id, key):
    """值班校对凭签发单交印。

    清样 digest 与当前版不符即签章过期：报冲突、保留旧版、不新增印次。
    同账号同幂等键重放读回原印次，重试本身不新增印次。
    """
    text(key, "idempotency key", 96)
    row = db.execute("SELECT * FROM proof_sheets WHERE sheet_id=?", (sheet_id,)).fetchone()
    if row is None:
        raise Missing("Sign-off sheet does not exist")
    saved = db.execute("SELECT fingerprint,run_no FROM print_requests WHERE actor=? AND key=?",
                       (actor.name, key)).fetchone()
    fingerprint = digest(["submit_print", sheet_id, row["proof_digest"]])
    if saved is not None:
        if saved["fingerprint"] != fingerprint:
            raise Conflict("Idempotency key belongs to different content")
        existing = db.execute("SELECT * FROM print_runs WHERE run_no=?", (saved["run_no"],)).fetchone()
        return {"run_no": existing["run_no"], "sheet_id": existing["sheet_id"],
                "batch_id": existing["batch_id"], "print_opinion": existing["print_opinion"],
                "proof_digest": existing["proof_digest"], "replayed": True}
    batch = _batch_row(db, row["batch_id"])
    if row["proof_digest"] != batch["proof_digest"]:
        raise Conflict("签章过期：清样已变，签发单与当前版不符", details={
            "sheet_id": sheet_id, "sheet_digest": row["proof_digest"],
            "current_digest": batch["proof_digest"]})
    run_no = db.execute(
        "INSERT INTO print_runs(batch_id,sheet_id,proof_digest,print_opinion,actor) "
        "VALUES (?,?,?,?,?)",
        (row["batch_id"], sheet_id, row["proof_digest"], row["print_opinion"], actor.name)).lastrowid
    db.execute("INSERT INTO print_requests(actor,key,fingerprint,run_no) VALUES (?,?,?,?)",
               (actor.name, key, fingerprint, run_no))
    journal.append(db, actor.name, "print_run", None,
                   {"run_no": run_no, "sheet_id": sheet_id, "batch_id": row["batch_id"],
                    "print_opinion": row["print_opinion"], "proof_digest": row["proof_digest"]})
    return {"run_no": run_no, "sheet_id": sheet_id, "batch_id": row["batch_id"],
            "print_opinion": row["print_opinion"], "proof_digest": row["proof_digest"],
            "replayed": False}


def list_print_runs(db, batch_id):
    _batch_row(db, batch_id)
    return [{"run_no": row["run_no"], "sheet_id": row["sheet_id"], "print_opinion": row["print_opinion"],
             "proof_digest": row["proof_digest"], "actor": row["actor"], "created": row["created"]}
            for row in db.execute(
                "SELECT * FROM print_runs WHERE batch_id=? ORDER BY run_no", (batch_id,))]
