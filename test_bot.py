#!/usr/bin/env python3
"""
test_bot.py — Comprehensive end-to-end test suite for Vera 2.0
"""

import sys
import json
import time
import threading
from pathlib import Path
from urllib import request as urlrequest, error as urlerror

import socket
from bot import run_server, compose, GLOBAL_STORE

def find_free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("", 0))
    port = s.getsockname()[1]
    s.close()
    return port

PORT = find_free_port()
BASE_URL = f"http://127.0.0.1:{PORT}"

def post_json(path: str, data: dict):
    url = f"{BASE_URL}{path}"
    body = json.dumps(data).encode("utf-8")
    req = urlrequest.Request(url, data=body, headers={"Content-Type": "application/json", "Connection": "close"})
    try:
        resp = urlrequest.urlopen(req, timeout=5)
        return json.loads(resp.read().decode("utf-8")), resp.getcode()
    except urlerror.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8")), e.code
        except:
            return None, e.code

def get_json(path: str):
    url = f"{BASE_URL}{path}"
    req = urlrequest.Request(url, headers={"Accept": "application/json", "Connection": "close"})
    resp = urlrequest.urlopen(req, timeout=5)
    return json.loads(resp.read().decode("utf-8")), resp.getcode()

def main():
    print("==================================================")
    print("VERA 2.0 AUTOMATED TEST HARNESS")
    print("==================================================")
    GLOBAL_STORE.clear()

    # 1. Start Server in background thread
    server_thread = threading.Thread(target=run_server, args=(PORT,), daemon=True)
    server_thread.start()
    time.sleep(0.5)

    # 2. Test /v1/healthz and /v1/metadata
    health, code = get_json("/v1/healthz")
    assert code == 200 and health["status"] == "ok", f"Healthz failed: {health}"
    print("[PASS] GET /v1/healthz:", health)

    meta, code = get_json("/v1/metadata")
    assert code == 200 and meta["version"] == "2.0.0", f"Metadata failed: {meta}"
    print("[PASS] GET /v1/metadata:", meta["team_name"])

    # 3. Test Context Push (Version 2)
    res, code = post_json("/v1/context", {
        "scope": "category",
        "context_id": "dentists",
        "version": 2,
        "payload": {"slug": "dentists", "voice": {"tone": "peer_clinical"}}
    })
    assert code == 200 and res["accepted"] is True, f"Category push failed: {res}"
    print("[PASS] POST /v1/context (Category v2)")

    # 4. Test Idempotency (same version 2 re-pushed returns 200 accepted)
    res, code = post_json("/v1/context", {
        "scope": "category",
        "context_id": "dentists",
        "version": 2,
        "payload": {"slug": "dentists"}
    })
    assert code == 200 and res["accepted"] is True, f"Idempotent push failed: {res}"
    print("[PASS] POST /v1/context (Idempotent 200 on same version)")

    # 5. Test Stale Version (version 1 < current version 2 returns 409)
    res, code = post_json("/v1/context", {
        "scope": "category",
        "context_id": "dentists",
        "version": 1,
        "payload": {"slug": "dentists"}
    })
    assert code == 409 and res["accepted"] is False, f"Stale version check failed: {res}"
    print("[PASS] POST /v1/context (409 on Stale Version)")

    # 5. Load full dataset into server
    exp_dir = Path(__file__).parent / "dataset" / "expanded"
    for f in (exp_dir / "categories").glob("*.json"):
        d = json.load(open(f, encoding="utf-8"))
        post_json("/v1/context", {"scope": "category", "context_id": d["slug"], "version": 2, "payload": d})

    for f in (exp_dir / "merchants").glob("*.json"):
        d = json.load(open(f, encoding="utf-8"))
        post_json("/v1/context", {"scope": "merchant", "context_id": d["merchant_id"], "version": 1, "payload": d})

    for f in (exp_dir / "customers").glob("*.json"):
        d = json.load(open(f, encoding="utf-8"))
        post_json("/v1/context", {"scope": "customer", "context_id": d["customer_id"], "version": 1, "payload": d})

    for f in (exp_dir / "triggers").glob("*.json"):
        d = json.load(open(f, encoding="utf-8"))
        post_json("/v1/context", {"scope": "trigger", "context_id": d["id"], "version": 1, "payload": d})

    health, _ = get_json("/v1/healthz")
    print(f"[PASS] Contexts Loaded: {health['contexts_loaded']}")

    # 6. Test /v1/tick
    test_trigs = ["trg_001_research_digest_dentists", "trg_003_recall_due_priya"]
    res, code = post_json("/v1/tick", {"now": "2026-04-26T10:30:00Z", "available_triggers": test_trigs})
    assert code == 200 and len(res["actions"]) == 2, f"Tick failed: {res}"
    print(f"[PASS] POST /v1/tick produced {len(res['actions'])} actions successfully")

    # 8. Test Auto-Reply Handling in /v1/reply
    conv_id = "test_conv_auto"
    auto_msg = "Thank you for contacting us! Our team will respond shortly."
    r1, _ = post_json("/v1/reply", {"conversation_id": conv_id, "merchant_id": "m_001_drmeera_dentist_delhi", "message": auto_msg, "turn_number": 1})
    assert r1["action"] == "end", f"Turn 1 auto-reply expected end, got {r1}"
    print("[PASS] Turn 1 Auto-reply: Correctly detected canned auto-reply and ENDED gracefully!")

    # 8. Test Intent Transition in /v1/reply
    conv_intent = "test_conv_intent"
    r_intent, _ = post_json("/v1/reply", {"conversation_id": conv_intent, "merchant_id": "m_001_drmeera_dentist_delhi", "message": "Ok lets do it. Whats next?", "turn_number": 2})
    assert r_intent["action"] == "send", f"Intent action expected send, got {r_intent}"
    body = r_intent["body"].lower()
    assert any(w in body for w in ["done", "sending", "draft", "here", "confirm", "proceed", "next"]), "Intent missing action words"
    assert not any(w in body for w in ["would you", "do you", "can you tell", "what if", "how about"]), "Intent has qualifying questions"
    print("[PASS] Intent Transition: Instantly switched to ACTION mode with zero qualification questions!")

    # 9. Test Hostile / Opt-out Handling in /v1/reply
    conv_hostile = "test_conv_hostile"
    r_hostile, _ = post_json("/v1/reply", {"conversation_id": conv_hostile, "merchant_id": "m_001_drmeera_dentist_delhi", "message": "Stop messaging me. This is useless spam.", "turn_number": 2})
    assert r_hostile["action"] == "end", f"Hostile expected end, got {r_hostile}"
    print("[PASS] Hostile Handling: Correctly ENDED immediately and respectfully!")

    print("\nALL 9 END-TO-END TEST SUITES PASSED FLAWLESSLY!", flush=True)
    import os
    os._exit(0)

if __name__ == "__main__":
    main()
