"""Disabled-by-default, bounded deep OCR pilot using existing Photo Tagger internals.

No persistent OCR text, image, or medical result. One process only; restart loses
pilot jobs. A configured owner/identity/member mapping is required per photo.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from flask import jsonify, request, session
from deep_analysis import SCHEMA, from_ocr_table

TTL = 900
MAX_JOBS = 32

ENGINES = ("baidu", "glm")
DEFAULT_ENGINE = "baidu"

def local_ready(engine=None):
    if engine is None:
        return any(local_ready(item) for item in ENGINES)
    return (engine in ENGINES
            and os.environ.get("PHOTO_TAGGER_DEEP_ENABLED")=="true"
            and os.environ.get("PHOTO_TAGGER_DEEP_LOCAL_"+engine.upper()+"_VERIFIED")=="true"
            and os.environ.get("PHOTO_TAGGER_AI_PRIVATE_MLX_VERIFIED")=="true")

def register(app, *, owner_context, session_context, credential_reader, live_photo, analyze, poll, legacy_token):
    jobs={}; lock=threading.Lock()

    def token():
        return credential_reader("deep")

    def policy(owner, photo):
        # Trusted operator config; never accept mappings or scopes from a caller.
        policy_file=os.environ.get("PHOTO_TAGGER_DEEP_POLICY_FILE","")
        if policy_file:
            try:
                with open(policy_file,encoding="utf-8") as stream: raw=stream.read(262145)
            except OSError as exc: raise ValueError("policy unavailable") from exc
            if len(raw)>262144: raise ValueError("policy too large")
        else: raw=os.environ.get("PHOTO_TAGGER_DEEP_POLICY","{}")
        cfg=json.loads(raw)
        if not isinstance(cfg,dict) or cfg.get("owner")!=owner: raise ValueError()
        entry=cfg.get("photos",{}).get(str(photo))
        if not isinstance(entry,dict) or set(entry)!={"identity","members"}: raise ValueError()
        identity=entry["identity"]; members=entry["members"]
        if not isinstance(identity,dict) or set(identity)!={"photo_id","filename","taken_time","filesize"} or identity["photo_id"]!=photo: raise ValueError()
        if not isinstance(identity["filename"],str) or not identity["filename"] or type(identity["taken_time"]) is not int or type(identity["filesize"]) is not int: raise ValueError()
        if not isinstance(members,dict) or not members or len(members)>16 or any(not isinstance(k,str) or not k or not isinstance(v,str) or not v for k,v in members.items()): raise ValueError()
        digest=hashlib.sha256(json.dumps(entry,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        return identity,members,digest

    def check_live(ctx,owner,photo,identity):
        if not ctx or ctx[0]!=owner: raise RuntimeError()
        live=live_photo(ctx[2],photo)
        actual=dict(photo_id=live["photo_id"],filename=live["filename"],taken_time=live["time"],filesize=live["filesize"])
        if actual!=identity or "健檢" not in {t[1] for t in live["tags"]}: raise RuntimeError()

    def auth(scope):
        secret=token()
        others=[credential_reader(r) for r in ("analyze","write","approve","results")]
        others += [legacy_token,os.environ.get("PHOTO_TAGGER_API_TOKEN",""),os.environ.get("PHOTO_TAGGER_HOTEL_TAG_API_TOKEN","")]
        if not local_ready() or len(secret)<32 or secret in others:
            return None,(jsonify(ok=False,error="Deep analysis disabled"),503)
        if not request.is_secure: return None,(jsonify(ok=False,error="HTTPS required"),403)
        if not hmac.compare_digest(request.headers.get("Authorization","").encode(),("Bearer "+secret).encode()):
            return None,(jsonify(ok=False,error="Invalid token"),401)
        if scope not in os.environ.get("PHOTO_TAGGER_DEEP_SCOPES","").split(","):
            return None,(jsonify(ok=False,error="Missing scope"),403)
        ctx=owner_context()
        if not ctx: return None,(jsonify(ok=False,error="Trusted owner unavailable"),503)
        return ctx[0],None

    def prune():
        now=time.monotonic()
        for key in list(jobs):
            if jobs[key]["expires"]<=now: del jobs[key]

    def internal_response(fn, path, nas_token, *args, **kwargs):
        with app.test_request_context(path):
            session["nas_session_token"]=nas_token
            response=fn(*args,**kwargs)
            obj,code=response if isinstance(response,tuple) else (response,200)
            if code!=200: raise RuntimeError()
            data=obj.get_json(silent=True)
            if not isinstance(data,dict) or data.get("ok") is not True: raise RuntimeError()
            return data

    @app.post("/api/v1/deep/jobs")
    def create_deep_job():
        owner,error=auth("deep:analyze")
        if error: return error
        if request.content_length is None or request.content_length>1024: return jsonify(ok=False,error="Invalid payload"),400
        body=request.get_json(silent=True); idem=request.headers.get("Idempotency-Key","")
        if not isinstance(body,dict) or set(body) not in ({"photo_id","schema"},{"photo_id","schema","ocr_engine"}) or body["schema"]!=SCHEMA or type(body["photo_id"]) is not int or body["photo_id"]<1 or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}",idem):
            return jsonify(ok=False,error="Invalid request"),400
        engine=body.get("ocr_engine",DEFAULT_ENGINE)
        if not isinstance(engine,str) or engine not in ENGINES:
            return jsonify(ok=False,error="Invalid OCR engine"),400
        if not local_ready(engine):
            return jsonify(ok=False,error="OCR engine unavailable"),503
        photo=body["photo_id"]
        try: identity,members,digest=policy(owner,photo)
        except (ValueError,TypeError,AttributeError): return jsonify(ok=False,error="Photo not authorized"),403
        keyhash=hashlib.sha256(idem.encode()).hexdigest()
        with lock:
            prune()
            for ident,j in jobs.items():
                if j["owner"]==owner and j["idem"]==keyhash:
                    if j["photo"]!=photo or j["policy"]!=digest or j["engine"]!=engine: return jsonify(ok=False,error="Idempotency conflict"),409
                    return jsonify(ok=True,job_id=ident,status=j["status"],ocr_engine=engine),200
            if len(jobs)>=MAX_JOBS or any(j["status"] in ("starting","queued") for j in jobs.values()):
                return jsonify(ok=False,error="Deep worker busy"),429
            ident=secrets.token_hex(16)
            job=dict(owner=owner,photo=photo,policy=digest,idem=keyhash,engine=engine,status="starting",expires=time.monotonic()+TTL)
            jobs[ident]=job
        try:
            ctx=session_context()
            check_live(ctx,owner,photo,identity)
            data=internal_response(analyze,f"/api/photos/{photo}/analyze?space=personal",ctx[1],photo,external_ai=True,deep_identity=identity,deep_engine=engine)
            task=data.get("ocr_task")
            if not isinstance(task,str) or not re.fullmatch(r"[0-9a-f]{32}",task): raise RuntimeError()
            with lock:
                job["task"]=task; job["status"]="queued"; job["expires"]=time.monotonic()+TTL
            return jsonify(ok=True,job_id=ident,status="queued",ocr_engine=engine),202
        except Exception:
            with lock: job["status"]="failed"
            return jsonify(ok=False,job_id=ident,status="failed",error="Deep analysis unavailable"),502

    @app.get("/api/v1/deep/jobs/<ident>")
    def get_deep_job(ident):
        owner,error=auth("deep:results")
        if error: return error
        with lock:
            prune(); job=jobs.get(ident)
            if not job or job["owner"]!=owner: return jsonify(ok=False,error="Job not found"),404
            state=job["status"]; photo=job["photo"]; task=job.get("task"); engine=job["engine"]
        try: identity,members,digest=policy(owner,photo)
        except (ValueError,TypeError,AttributeError): return jsonify(ok=False,error="Photo not authorized"),403
        if digest!=job["policy"]: return jsonify(ok=False,error="Policy changed"),403
        if not local_ready(engine): return jsonify(ok=False,error="OCR engine unavailable"),503
        if state not in ("queued","complete"):
            return jsonify(ok=True,job_id=ident,status=state)
        try:
            ctx=session_context()
            check_live(ctx,owner,photo,identity)
            data=internal_response(poll,f"/api/photo-ocr/{task}",ctx[1],task)
            status=data.get("status")
            if status in ("queued","running"): return jsonify(ok=True,job_id=ident,status=status)
            ocr=data.get("ocr")
            if status=="failed":
                with lock: job["status"]="failed"; job.pop("task",None)
                return jsonify(ok=True,job_id=ident,status="failed")
            if status!="complete" or not isinstance(ocr,dict) or ocr.get("engine")!=engine: raise RuntimeError()
            try: result=from_ocr_table(ocr.get("text"),photo,members)
            except ValueError:
                with lock: job["status"]="needs_review"
                return jsonify(ok=True,job_id=ident,status="needs_review")
            # Recheck policy and permission before releasing sensitive result.
            current,error=auth("deep:results")
            if error: return error
            if not local_ready(engine): return jsonify(ok=False,error="OCR engine unavailable"),503
            if current!=owner or policy(owner,photo)[2]!=digest: return jsonify(ok=False,error="Policy changed"),403
            check_live(session_context(),owner,photo,identity)
            with lock:
                if jobs.get(ident) is not job or job["expires"]<=time.monotonic(): return jsonify(ok=False,error="Job expired"),404
                job["status"]="complete"
            return jsonify(ok=True,job_id=ident,status="complete",ocr_engine=engine,result=result)
        except Exception:
            # Poll transport failure is retryable, no new image submission.
            return jsonify(ok=False,job_id=ident,status="queued",error="Result unavailable"),502
