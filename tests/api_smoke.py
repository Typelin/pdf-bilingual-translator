"""End-to-end checks against a running app and tests/mock_openai.py.

python api_smoke.py <app_url> <mock_v1_url> <sample.pdf> <data_dir>
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

sys.stdout.reconfigure(encoding="utf-8")

APP, MOCK, PDF, DATA = sys.argv[1].rstrip("/"), sys.argv[2].rstrip("/"), Path(sys.argv[3]), Path(sys.argv[4])
c = httpx.Client(base_url=APP, timeout=120)
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def post(path, **kw):
    return c.post(path, **kw)


def wait_job(doc_id: str, timeout: float = 900) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        meta = c.get(f"/api/docs/{doc_id}").json()
        job = meta.get("job") or {}
        if job.get("status") in ("done", "error", "cancelled"):
            return meta
        time.sleep(1)
    return c.get(f"/api/docs/{doc_id}").json()


def profile(name, model, key, effort="off", supported=False, term=True):
    r = post("/api/profiles", json={"kind": "api", "name": name, "base_url": MOCK, "model": model,
                                    "api_key": key, "reasoning_effort": effort,
                                    "reasoning_supported": supported, "term_extraction": term})
    assert r.status_code == 200, r.text
    return r.json()


# ---- state & provider probing --------------------------------------------------
st = c.get("/api/state").json()
if Path(st["data_dir"]).resolve() != DATA.resolve() or st["profiles"] or st["setup_done"]:
    raise RuntimeError("請使用全新的測試資料夾，避免更動現有設定。")
check("初始狀態未完成引導", st["setup_done"] is False)
check("目標語言固定 zh-TW", st["target_lang"] == "zh-TW")

r = post("/api/provider/models", json={"base_url": MOCK, "api_key": "sk-test-ok"}).json()
check("模型清單取得成功", r.get("ok") is True, str(r.get("models")))
check("模型清單濾掉非對話模型",
      r.get("ok") and not any(x in m for m in r["models"] for x in ("embedding", "tts", "whisper", "dall-e", "image", "codex", "realtime", "moderation", "-pro")))
r = post("/api/provider/models", json={"base_url": MOCK, "api_key": "sk-wrong-key-123456"}).json()
check("錯誤金鑰顯示 401 說明", r.get("ok") is False and "401" in r.get("error", ""), r.get("error"))
r = post("/api/provider/models", json={"base_url": MOCK, "api_key": "sk-test-noquota"}).json()
check("沒額度的金鑰仍可列出模型（與 OpenAI 相同）", r.get("ok") is True)
r = post("/api/provider/models", json={"base_url": "http://127.0.0.1:9/v1", "api_key": "x"}).json()
check("連不上時顯示中文錯誤", r.get("ok") is False and "連不上" in r.get("error", ""), r.get("error"))

r = post("/api/provider/test", json={"base_url": MOCK, "api_key": "sk-test-ok", "model": "gpt-5-mini"}).json()
check("gpt-5-mini 測試成功且支援思考強度", r.get("ok") and r.get("reasoning_supported") is True, json.dumps(r, ensure_ascii=False)[:200])
check("測試譯文是繁體中文", r.get("ok") and any(ch in r.get("sample", "") for ch in "實標準演算法應"), r.get("sample"))
r = post("/api/provider/test", json={"base_url": MOCK, "api_key": "sk-test-ok", "model": "gpt-4o-mini"}).json()
check("gpt-4o-mini 不支援思考強度（選項會隱藏）", r.get("ok") and r.get("reasoning_supported") is False)
r = post("/api/provider/test", json={"base_url": MOCK, "api_key": "sk-test-ok", "model": "gpt-5.1", "reasoning_effort": "minimal"}).json()
check("gpt-5.1 不接受 minimal 會被指出", r.get("ok") and r.get("effort_ok") is False, r.get("effort_note"))
check("gpt-5.1 可以關閉思考", r.get("ok") and r.get("reasoning_off_supported") is True, json.dumps(r, ensure_ascii=False)[:200])
r = post("/api/provider/test", json={"base_url": MOCK, "api_key": "sk-test-ok", "model": "gpt-5-mini", "reasoning_effort": "none"}).json()
check("gpt-5-mini 不能關閉思考會被指出", r.get("ok") and r.get("reasoning_off_supported") is False and r.get("effort_ok") is False, r.get("effort_note"))
r = post("/api/provider/test", json={"base_url": MOCK, "api_key": "sk-test-noquota", "model": "gpt-5-mini"}).json()
check("沒額度時明確說明 insufficient_quota", r.get("ok") is False and "額度" in r.get("error", ""), r.get("error"))
r = post("/api/provider/test", json={"base_url": MOCK, "api_key": "sk-test-ok", "model": "gpt-9-imaginary"}).json()
check("不存在的模型顯示 404 說明", r.get("ok") is False and "404" in r.get("error", ""), r.get("error"))
r = post("/api/provider/test", json={"kind": "free", "engine": "google"}).json()
check("免費 Google 渠道可用", r.get("ok") is True, r.get("sample"))

# ---- profiles & key storage ---------------------------------------------------------
p_ok = profile("測試 gpt-5-mini", "gpt-5-mini", "sk-test-ok", "low", True)
check("儲存設定後只回傳遮罩後的金鑰", p_ok.get("has_key") and "sk-test-ok" not in json.dumps(p_ok), p_ok.get("key_hint"))
settings_text = (DATA / "settings.json").read_text("utf-8")
check("settings.json 不含金鑰", "sk-test" not in settings_text)
check("金鑰存在 Windows 認證管理員", c.get("/api/state").json()["secret_backend"] == "keyring")
r = post("/api/profiles", json={"kind": "api", "base_url": "ftp://x", "model": "m", "api_key": "k"})
check("錯誤網址被拒並顯示中文", r.status_code == 400 and "http" in r.json()["detail"], r.json().get("detail"))
r = post("/api/profiles", json={"kind": "api", "base_url": MOCK, "model": "gpt-5-mini"})
check("API 設定缺金鑰被拒", r.status_code == 400, r.json().get("detail"))
p_free = post("/api/profiles", json={"kind": "free", "engine": "google", "activate": False}).json()
check("免費渠道設定可儲存", p_free.get("kind") == "free")
post(f"/api/profiles/{p_ok['id']}/activate")
post("/api/setup/done")
check("完成引導後狀態保存", c.get("/api/state").json()["setup_done"] is True)

# ---- upload ---------------------------------------------------------------------------
r = post("/api/docs", files={"file": ("不是PDF.txt", b"hello", "text/plain")})
check("非 PDF 被拒", r.status_code == 400, r.json().get("detail"))
before_upload = {p for folder in ("library", "tmp") for p in (DATA / folder).iterdir()}
r = post("/api/docs", files={"file": ("壞掉 的檔案.pdf", b"%PDF-1.4 garbage", "application/pdf")})
check("損壞 PDF 被拒並說明", r.status_code == 400, r.json().get("detail"))
after_upload = {p for folder in ("library", "tmp") for p in (DATA / folder).iterdir()}
check("拒絕損壞 PDF 後書庫和暫存區都沒有殘檔", not after_upload - before_upload)
r = post("/api/docs", files={"file": ("FIPS 203 測試 文件.pdf", PDF.read_bytes(), "application/pdf")})
doc = r.json()
check("中文含空格檔名匯入成功", r.status_code == 200 and doc.get("name") == "FIPS 203 測試 文件", doc.get("name"))
check("讀到頁數與目錄", doc.get("pages", 0) > 0 and doc.get("toc_count", 0) > 0, f"{doc.get('pages')} 頁 / {doc.get('toc_count')} 筆目錄")
doc_id = doc["id"]
r = post(f"/api/docs/{doc_id}/translate", json={"pages": "0-3"})
check("頁碼超出範圍被拒", r.status_code == 400, r.json().get("detail"))
r = post(f"/api/docs/{doc_id}/translate", json={"pages": "abc"})
check("頁碼格式錯誤被拒", r.status_code == 400, r.json().get("detail"))

# ---- translate through mock OpenAI (reasoning low) ----------------------------------------
r = post(f"/api/docs/{doc_id}/translate", json={"pages": "1-3", "profile_id": p_ok["id"]})
check("送出翻譯", r.status_code == 200, r.text[:200])
queued_id = post("/api/docs", files={"file": ("排隊.pdf", PDF.read_bytes(), "application/pdf")}).raise_for_status().json()["id"]
queued_path = f"/api/docs/{queued_id}"
post(queued_path + "/translate", json={"pages": "1", "profile_id": p_free["id"]}).raise_for_status()
for did, profile_used, status in ((doc_id, p_ok, "running"), (queued_id, p_free, "queued")):
    actual = c.get(f"/api/docs/{did}").json()["job"]["status"]
    response = c.delete(f"/api/profiles/{profile_used['id']}")
    check(f"{status} 任務禁止刪除使用中的服務組", actual == status and response.status_code == 400
          and "取消後再刪除" in response.json().get("detail", ""), actual)
post(queued_path + "/cancel").raise_for_status()
c.delete(queued_path).raise_for_status()
meta = wait_job(doc_id)
job = meta.get("job") or {}
check("API 翻譯完成", job.get("status") == "done", f"{job.get('status')} {job.get('error')}")
res = meta.get("result") or {}
check("產生譯文與雙語 PDF", res.get("has_mono") and res.get("has_dual"))
check("記錄 token 用量", bool(res.get("token_usage")), json.dumps(res.get("token_usage"))[:200])
post(f"/api/docs/{doc_id}/translate", json={"pages": "5-6", "profile_id": p_ok["id"]}).raise_for_status()
merged = wait_job(doc_id)
check("分段累加 1-3,5-6", merged["job"]["status"] == "done" and merged["result"]["pages"] == "1-3,5-6")
post(f"/api/docs/{doc_id}/translate", json={"pages": "5-6", "profile_id": p_ok["id"], "ignore_cache": True}).raise_for_status()
fresh = wait_job(doc_id)
used = sum(u.get("total", 0) for u in fresh["result"]["token_usage"].values())
check("略過快取會重新送出所選頁面", fresh["job"]["status"] == "done" and fresh["result"]["pages"] == "5-6" and used > 0)
ledger = c.get("/api/usage").raise_for_status().json()
check("用量帳本與翻譯結果相符", ledger["recent"][0]["total"] == used and ledger["totals"]["month"]["total"] == sum(e["total"] for e in ledger["recent"]) > 0)
post(f"/api/docs/{doc_id}/reading", json={"page": 5, "section": "測試章節", "offset": 0.3}).raise_for_status()
check("閱讀位置與章節可取回", c.get(f"/api/docs/{doc_id}").json()["reading"]["page"] == 5)
for kind in ("original", "mono", "dual"):
    rr = c.get(f"/api/docs/{doc_id}/file/{kind}")
    check(f"下載 {kind} 正常", rr.status_code == 200 and rr.content[:4] == b"%PDF", rr.headers.get("content-disposition"))
rr = c.get(f"/api/docs/{doc_id}/file/dual?download=1")
check("下載檔名為中文", "%E9%9B%99%E8%AA%9E" in rr.headers.get("content-disposition", ""))

# ---- failure modes ----------------------------------------------------------------------
p_nq = profile("沒額度", "gpt-5-mini", "sk-test-noquota")
t0 = time.time()
post(f"/api/docs/{doc_id}/translate", json={"pages": "7", "profile_id": p_nq["id"]})
meta = wait_job(doc_id, 120)
job = meta["job"]
check("沒額度時立刻失敗並說明", job["status"] == "error" and "額度" in (job.get("error") or ""), f"{round(time.time()-t0,1)}s {job.get('error')}")
check("失敗後保留上一次的譯文", (meta.get("result") or {}).get("has_mono") is True)

p_qa = profile("中途用完", "gpt-5-mini", "sk-test-quota-after", term=False)
t0 = time.time()
post(f"/api/docs/{doc_id}/translate", json={"pages": "1-12", "profile_id": p_qa["id"], "ignore_cache": True})
meta = wait_job(doc_id, 600)
job = meta["job"]
check("翻譯中途額度用完會停止並說明", job["status"] == "error" and "額度" in (job.get("error") or ""), f"{round(time.time()-t0,1)}s {job.get('error')}")

p_rl = profile("暫時限流", "gpt-4o-mini", "sk-test-ratelimit", term=False)
post(f"/api/docs/{doc_id}/translate", json={"pages": "8", "profile_id": p_rl["id"]})
meta = wait_job(doc_id, 600)
check("暫時限流會自動重試後完成", meta["job"]["status"] == "done", f"{meta['job'].get('status')} {meta['job'].get('error')}")

# ---- streaming, cancel and resume -----------------------------------------------------------
# The first chunk is published while later pages are still being translated.
r = post(f"/api/docs/{doc_id}/translate", json={"pages": None, "profile_id": p_ok["id"], "ignore_cache": True})
check("送出整份重翻", r.status_code == 200, r.text[:200])
seen_partial = None
for _ in range(600):
    meta = c.get(f"/api/docs/{doc_id}").json()
    job, res = meta["job"], meta.get("result") or {}
    if job["status"] == "running" and job.get("done_pages"):
        seen_partial = (job["done_pages"], res.get("pages"), res.get("version"))
        break
    if job["status"] not in ("queued", "running"):
        break
    time.sleep(0.2)
check("流式：翻好一段就先顯示", bool(seen_partial) and seen_partial[1] == seen_partial[0] and seen_partial[2], str(seen_partial))
post(f"/api/docs/{doc_id}/cancel")
meta = wait_job(doc_id, 60)
kept = (meta.get("result") or {}).get("pages")
check("取消翻譯", meta["job"]["status"] == "cancelled", meta["job"].get("stage"))
check("取消後保留已翻好的頁", bool(kept) and kept != "1-8" and (meta.get("result") or {}).get("has_mono") is True, str(kept))
post(f"/api/docs/{doc_id}/translate", json={"pages": None, "profile_id": p_ok["id"]}).raise_for_status()
meta = c.get(f"/api/docs/{doc_id}").json()
for _ in range(50):
    if meta["job"].get("todo") is not None or meta["job"]["status"] not in ("queued", "running"):
        break
    time.sleep(0.1)
    meta = c.get(f"/api/docs/{doc_id}").json()
todo = meta["job"].get("todo")
meta = wait_job(doc_id)
check("續翻只補缺的頁", meta["job"]["status"] == "done" and meta["result"]["pages"] is None and todo and todo != "1-8",
      f"todo={todo} result={meta['result'].get('pages')}")
check("一致性檢查有結果", isinstance(meta["result"].get("consistency"), dict), json.dumps(meta["result"].get("consistency"), ensure_ascii=False)[:200])

# ---- free engine -----------------------------------------------------------------------------
post(f"/api/docs/{doc_id}/translate", json={"pages": "1-3", "profile_id": p_free["id"]})
meta = wait_job(doc_id, 600)
check("免費 Google 渠道翻譯完成", meta["job"]["status"] == "done", f"{meta['job'].get('status')} {meta['job'].get('error')}")

# ---- logs never contain keys ------------------------------------------------------------------
logs = "\n".join(p.read_text("utf-8", errors="replace") for p in (DATA / "logs").glob("*.log*"))
check("日誌不含任何金鑰", "sk-test-" not in logs)

# ---- cleanup: remove test profiles (and their Credential Manager entries) ---------------------
for p in (p_ok, p_nq, p_qa, p_rl, p_free):
    c.delete(f"/api/profiles/{p['id']}")
check("刪除設定時一併清除金鑰", c.get("/api/state").json()["profiles"] == [])

failed = [r for r in results if not r[1]]
print(f"\n{len(results) - len(failed)}/{len(results)} 通過", flush=True)
sys.exit(1 if failed else 0)
