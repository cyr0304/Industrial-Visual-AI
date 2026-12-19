"""在本机运行水印样片、逐帧缓存和独立媒体质检。"""

import argparse
import json
import msvcrt
import os
import re
import shutil
import sys
import time
import tempfile
from contextlib import contextmanager, nullcontext
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
R1 = ROOT.parent / "tools/orchestrator"
sys.path.insert(0, str(R1))
from config import BLENDER, Blocked, Cancelled, digest, load, now, save, signature
from process_limits import run_video, video_cpu_policy, guard_local
from production_gate_adapter import (StagePressureHold, WorkerGateRequired, check_stage_boundary,
                                     production_profile_required, require_worker_start)
from resource_guard import owned_quota, policy
from approvals import check_approval

WORK = ROOT / "work/A"
CODE = ROOT / "src"
SCENE = CODE / "render_scene.py"
SCORE = CODE / "showcase-score-v2.wav"
SCORE_SHA = "e7a546b60b6bcc9e30e851c779a2942e250cedd722e2b10bc0968bf2c6956fb2"
def score_filter(seconds):
    # Approved original is exactly 35.9 s at 48k. Max formal contract is 60 s.
    if not 12<=seconds<=60: raise ValueError("formal score duration")
    if seconds<=35.9:
        route="[2:a]"
    else:
        route="[2:a]asplit=2[s0][s1];[s0][s1]acrossfade=d=0.35:c1=tri:c2=tri,"
    return route+f"atrim=duration={seconds},asetpts=PTS-STARTPTS,afade=t=out:st={seconds-.25}:d=0.25[score]"

TOOLS = WORK / "tools/ffmpeg-9.0.2-essentials_build/bin"
FFMPEG = TOOLS / "ffmpeg.exe"
FFPROBE = TOOLS / "ffprobe.exe"
FONT = Path("C:/Windows/Fonts/Noto Sans SC (TrueType).otf")
from video_artifact_lifecycle10 import approved_frame_certificate, make_terminal_proof, strip_new_png_volatile_metadata
from video_lifecycle12 import VideoFacts

DEFINITIONS = {"unified": (12,60,"全面展示"), "showcase": (20, 45, "产品展示"), "turntable": (8, 15, "环绕展示"),
               "exploded": (15, 30, "爆炸展示"), "operation": (15, 45, "工作原理"),
               "cutaway": (15, 30, "固定剖面")}
PROFILES = {"720": (1280, 720), "1080": (1920, 1080), "2160": (3840, 2160)}
STAGE_LIMITS = {"render": 180, "encode": 900, "media": 900, "decode": 900}


@contextmanager
def render_lock():
    if production_profile_required(WORK):
        require_worker_start("video", WORK, None)
    WORK.mkdir(parents=True, exist_ok=True)
    with (WORK / "queue.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def validate(cad, config, *, fixture_evaluation=False, local_upload=False):
    schema = load(CODE / "video_config.schema.json")
    if not isinstance(config, dict) or not set(schema["required"]) <= config.keys() <= schema["properties"].keys():
        raise Blocked("样片配置缺少必填项或包含未知字段。")
    if not cad.resolve().is_relative_to(WORK / "cad"):
        raise Blocked("CAD 阶段必须来自 3-4 独立目录。")
    state = load(cad / "state.json")
    adopted=False
    if state["status"]!="PASS" and local_upload and not fixture_evaluation:
        from iva14_runtime import life
        from iva14_cad_adoption import effective
        active=life()
        adopted=bool(active and cad==active.store.work/"cad"/active.job and config.get("product_id")==active.job
                     and effective(active.store,active.job,config.get("template"),attempt=active.attempt))
    if state["status"] != "PASS" and not adopted:
        raise Blocked("CAD 尚未通过独立验收。")
    template = config.get("template")
    if not isinstance(template, str) or template not in DEFINITIONS:
        raise Blocked("模板不存在。")
    low, high, _ = DEFINITIONS[template]
    seconds = config.get("seconds")
    product = config["product_id"]
    revision = config.get("product_revision")
    from iva14_runtime import tiny as tiny14
    short=bool(local_upload and template=="showcase" and tiny14(product))
    if (type(seconds) is not int or not (seconds==1 if short else low <= seconds <= high)
            or not isinstance(product, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", product)
            or type(revision) is not int or revision < 1
            or not isinstance(config["title"], str) or not 1 <= len(config["title"]) <= 24
            or config.get("template_version") != "1.0"):
        raise Blocked("样片配置的时长、产品、版本或标题无效。")
    meta = load(cad / "receive/source.json")
    catalog=meta.get("source_kind")=="AUTHORED_CATALOG_GLB"
    if catalog:
        from showcase_catalog_b2 import PIN
        if state.get("source_kind")!="AUTHORED_CATALOG_GLB" or not local_upload or template!="unified" or config["input_sha256"]!=PIN or WORK!=Path(r"X:\IVA-SAMPLE-RENDER\release\Phase3\phase3-4\work\A"):raise Blocked("B2 资产身份或隔离范围不匹配")
    if local_upload:
        receipt_path = WORK / "upload" / product / "receipt.json"
        if (template not in {"unified","showcase", "turntable", "exploded"} or fixture_evaluation or revision != 1
                or cad != WORK / "cad" / product or not receipt_path.is_file()):
            raise Blocked("上传任务仅支持本地展示类审核片。")
        receipt = load(receipt_path)
        if (receipt.get("local_processing") is not True
                or receipt.get("input_sha256") != config["input_sha256"]
                or receipt.get("source_kind")== "AUTHORED_CATALOG_GLB" and not catalog
                or config["authorization_id"] != (f"已验证B2资产-{product}" if catalog else f"本机上传-{product}")):
            raise Blocked("上传授权记录与 STEP 文件不符。")
    elif (config["authorization_id"] != f"A-自建-内部-{product}-{revision}"
          or meta["license_status"] != "自建技术夹具" or meta["file_name"] != product + ".step"
          or revision != 1 or product not in ("auto-demo", "valve-demo")):
        raise Blocked("当前资产未登记为自建技术夹具。")
    for field in ("motion_config_sha256", "section_config_sha256"):
        if field in config and (not isinstance(config[field], str) or not re.fullmatch(r"[a-f0-9]{64}", config[field])):
            raise Blocked("工程配置的 SHA-256 格式无效。")
    source_path=cad/("receive/input.glb" if catalog else "receive/input.step")
    if digest(source_path) != config.get("input_sha256") or state["input_sha256"] != config["input_sha256"]:
        raise Blocked("STEP 原件 SHA-256 与任务配置不匹配。")
    paths = {}
    for key, row in state["artifacts"].items():
        path = (cad / row["path"]).resolve()
        if not path.is_relative_to(cad) or digest(path) != row["sha256"]:
            raise Blocked(f"上游已验收产物失配。{key}")
        paths[key] = path
    for artifact, field in (("manifest", "scene_manifest_sha256"), ("blend", "blend_sha256"),
                            ("glb", "glb_sha256"), ("glb_qa", "glb_qa_sha256")):
        if state["artifacts"][artifact]["sha256"] != config.get(field):
            raise Blocked(f"已签名的配置不匹配。{field}")
    if template=="unified":
        from showcase_parity import create_plan
        expected,layout=create_plan(paths["manifest"],paths["glb"],config["glb_sha256"],config["scene_manifest_sha256"])
        if config.get("showcase_plan")!=expected or config.get("viewer_layout")!=layout or seconds!=expected["seconds"]:
            raise Blocked("成片策略或时长与已验收的 CAD 结构不符。")
    if local_upload and template == "exploded":
        from upload_variants import renderable
        if renderable(load(paths["manifest"]))[0] < 2:
            raise Blocked("几何展开至少需要两个可渲染实体。")
    if template in ("operation", "cutaway"):
        label = "运动" if template == "operation" else "剖面"
        if not fixture_evaluation:
            raise Blocked(f"缺少工程代表签认并与当前产品版本绑定的{label}配置。")
        candidate = ROOT / "evidence/A-自建工程复验" / (template + ".json")
        field = "motion_config_sha256" if template == "operation" else "section_config_sha256"
        if product != "valve-demo" or seconds != 15 or not candidate.is_file() or digest(candidate) != config.get(field):
            raise Blocked("自建夹具复验配置与已验证几何不符。")
        evidence = load(candidate)
        if (evidence["status"] != "PASS" or evidence["input_sha256"] != config["input_sha256"]
                or evidence["scene_manifest_sha256"] != config["scene_manifest_sha256"]):
            raise Blocked("自建夹具复验证据与当前 STEP 或场景失配。")
        paths["engineering"] = candidate
    elif fixture_evaluation:
        raise Blocked("自建工程复验只用于工作原理和固定剖面。")
    paths["source_input"]=source_path
    return paths


def make_overlay(path, profile, config, watermark=True, internal_view=False, compact=False):
    width, height = profile
    scale = width / 1920
    overlay = Image.new("RGBA", profile)
    draw = ImageDraw.Draw(overlay)

    def text_at(x, y, size, text, color, anchor="lt"):
        font = ImageFont.truetype(str(FONT), round(size * scale))
        draw.text((x * scale, y * scale), text, font=font, fill=color, anchor=anchor)

    if config["template"]=="unified":
        text_at(67,57,39,"全面展示", (227,235,233,255))
        text_at(1852,996,36,"元构智控  /  IVA", (215,227,225,255),"rt")
        overlay.save(path)
        return
    if compact:
        text_at(64, 57, 28, config["title"], (239, 246, 245, 255))
        text_at(1854, 57, 24, "本机审阅 · 审核用", (241, 213, 160, 255), "rt")
        description = "STEP 几何 · 展示色"
        if config["template"] == "exploded":
            description += " · 展开为示意，不代表实际拆装顺序"
        text_at(64, 1007, 21, description, (187, 205, 211, 255))
        text_at(1854, 1007, 21, "以批准工程资料为准", (187, 205, 211, 255), "rt")
        overlay.save(path)
        return

    draw.rectangle((74 * scale, 78 * scale, 116 * scale, 83 * scale), fill=(106, 216, 200, 255))
    uploaded = config["authorization_id"].startswith("本机上传-")
    text_at(74, 106, 28, "工业视觉 · 本机审阅" if uploaded else "工业视觉 · 技术夹具", (148, 207, 207, 255))
    text_at(72, 427, 63, config["title"], (244, 248, 250, 255))
    text_at(76, 523, 32, DEFINITIONS[config["template"]][2], (177, 204, 216, 255))
    text_at(76, 580, 22, "STEP 几何 · 展示色" if uploaded else "自建几何 · 展示色", (165, 189, 205, 255))
    if config["template"] == "exploded":
        text_at(76, 621, 22, "结构展示 · 不作为装配顺序", (165, 189, 205, 255))
        text_at(76, 673, 22, "实体间距为展示示意" if uploaded else "轮毂紧固件、法兰、轴承座", (165, 189, 205, 255))
    elif config["template"] == "operation":
        text_at(76, 621, 22, "阀芯、阀杆、手柄 · 1:1 示意", (165, 189, 205, 255))
        if internal_view:
            text_at(76, 666, 22, "内部观察 · 已隐藏固定外壳", (165, 189, 205, 255))
    elif config["template"] == "cutaway":
        text_at(76, 621, 22, "静止零位 · 固定平面", (165, 189, 205, 255))
        text_at(76, 666, 22, "金色为剖切面，通孔保留", (165, 189, 205, 255))
    text_at(76, 1008, 22, "可视化展示，具体以批准工程资料为准", (198, 211, 221, 255))
    if watermark:
        draw.rounded_rectangle((1648 * scale, 70 * scale, 1846 * scale, 125 * scale),
                               radius=8 * scale, fill=(46, 57, 65, 235), outline=(214, 177, 101, 255), width=max(1, round(scale)))
        text_at(1747, 97, 26, "审核用", (248, 213, 148, 255), "mm")
    overlay.save(path)


def chapter_rail(path,assembled,geometric=False):
    # One bounded atlas, not seven full-screen bitmaps. FFmpeg crops the current row.
    img=Image.new('RGBA',(1080,72*7));draw=ImageDraw.Draw(img)
    font=ImageFont.truetype(str(FONT),38)
    labels=("整体外观","多角度观察","360° 环绕","结构展开","几何细节","零件复原","完整产品") if assembled else ("整体外观","多角度观察","360° 环绕","表面细节","完整产品")
    if geometric:labels=tuple("几何展开" if i==3 else "复原" if i==5 else label for i,label in enumerate(labels))
    for i,label in enumerate(labels):
        y=i*72
        draw.rounded_rectangle((0,y+3,8,y+55),4,fill=(132,209,191,255))
        draw.text((29,y),f"{i+1:02d}   /   {label}",font=font,fill=(230,238,236,255),stroke_width=1,stroke_fill=(38,49,54,220))
    img.save(path)

def media_qa(video, report, count, profile):
    info = load(report)
    stream, = [item for item in info["streams"] if item.get("codec_type","video")=="video"]
    audio=[q for q in info["streams"] if q.get("codec_type")=="audio"]
    assert stream["codec_name"] == "h264" and stream["pix_fmt"] == "yuv420p"
    assert (stream["width"], stream["height"]) == profile
    assert Fraction(stream["r_frame_rate"]) == Fraction(stream["avg_frame_rate"]) == 30
    assert stream["nb_read_frames"] == str(count), "实际解码帧数与目标不符。"
    frames = [item for item in info["frames"] if item.get("media_type","video")=="video"]
    assert len(frames) == count and frames[0]["key_frame"] == 1
    tick = Fraction(stream["time_base"])
    assert all(abs(int(frame["best_effort_timestamp"]) * tick - Fraction(i, 30)) <= tick
               for i, frame in enumerate(frames))
    assert abs(Fraction(stream["duration"]) - Fraction(count, 30)) <= Fraction(1, 30000)
    atoms = []
    with video.open("rb") as handle:
        position = 0
        while position < video.stat().st_size:
            handle.seek(position)
            head = handle.read(8)
            assert len(head) == 8
            size = int.from_bytes(head[:4], "big")
            assert size >= 8
            atoms.append(head[4:].decode("ascii"))
            position += size
        assert position == video.stat().st_size
    assert atoms.index("moov") < atoms.index("mdat")
    return {"status": "PASS", "width": profile[0], "height": profile[1], "frames": count, "fps": 30,
            "time_base": stream["time_base"], "duration": stream["duration"], "fast_start": True, "audio": "AAC" if audio else "无声"}


def frames_ok(folder, indices):
    ledger = folder / "sha256.json"
    try:
        rows = load(ledger)
        expected = {f"{n:06d}.png" for n in indices} | {f"poses-{indices[0]:06d}.json"}
        return rows.keys() == expected and all(
            digest(folder / name) == sha for name, sha in rows.items())
    except (OSError, ValueError):
        return False


def executable_hashes():
    paths = (BLENDER, FFMPEG, FFPROBE, FONT, SCENE, Path(__file__),
             CODE / "process_limits.py", R1 / "limits.py", CODE / "video_config.schema.json", CODE / "approvals.py")
    missing = [path.name for path in paths if not path.is_file()]
    if missing:
        raise Blocked("本机执行依赖缺失。" + "、".join(missing))
    return {path.name: digest(path) for path in paths}


def review_approval(approval_path, review_job, config, profile_id=None):
    if not review_job or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,55}", review_job):
        raise Blocked("未指定经完整审查的样片任务。")
    review_root = WORK / "jobs" / review_job
    try:
        state = load(review_root / "state.json")
        video = (review_root / state["candidate"]).resolve()
        if (not video.is_relative_to(review_root) or state["status"] != "PASS"
                or state["config"] != config or state.get("mode", "review") != "review"
                or (profile_id is not None and state["profile"] != profile_id)
                or state["tools"][FONT.name] != digest(FONT)
                or digest(video) != state["media_qa"]["video_sha256"]):
            raise Blocked("样片未通过质检，或与正式候选配置失配。")
        record = load(approval_path)
        return check_approval(record, purpose="technical-review", config=config, artifact_sha256=digest(video))
    except (KeyError, OSError, ValueError) as error:
        raise Blocked(f"无法核验样片审批。{error}") from error


def run_job(cad, config, profile_id, job_name, *, approval_path=None, review_job=None,
            fixture_evaluation=False, local_upload=False, iva14_lifecycle=None):
    from iva14_runtime import current,mode_for
    shadow=current.get()
    def shadow_evidence(stage,fields=None):
        if shadow and shadow.get('lane')=='video' and mode_for(shadow['config'],'video',shadow['job'])=='SHADOW':
            shadow['event']('AUDIT_VIDEO_SHADOW',{'stage':stage,'pass_authority':False,**(fields or {})})
    shadow_evidence('WORKER_ENTERED')
    life = iva14_lifecycle
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,55}", job_name):
        raise ValueError("任务 ID 格式无效。")
    if config.get("template")=="unified" and (not local_upload or life is None or profile_id!="1080"):
        raise Blocked("正式综合影片必须由启用资源和生命周期门控的原生视频 Worker 生成。")
    if profile_id not in PROFILES:
        raise ValueError("输出规格无效。")
    target = WORK / "jobs" / job_name
    facts = VideoFacts.attach(WORK, target, config, local_upload)
    if life is not None and (not local_upload or target != life.target or config['product_id'] != life.job or facts is not None):
        raise ValueError('CONFLICT wrong native Attempt or mixed 12/14 reporters')
    if (facts is not None or life is not None) and target.exists():
        raise ValueError("candidate Attempt is immutable on retry; allocate a new Attempt")
    active = require_worker_start("video", WORK, target)
    if active is not None:
        check_stage_boundary("video", WORK, target)
    disk_policy = policy()
    upload_quota = owned_quota(target, WORK, disk_policy, Blocked)
    standard = approval_path is not None or review_job is not None
    if standard and job_name == review_job:
        raise ValueError("正式候选和审核样片必须使用不同的任务 ID。")
    target.mkdir(parents=True, exist_ok=True)
    state_path = target / "state.json"
    previous = load(state_path) if state_path.is_file() else None
    if previous:
        attempts = target / "attempts"
        attempts.mkdir(exist_ok=True)
        save(attempts / f"{time.time_ns()}.json", previous)
    from iva14_runtime import tiny as tiny14
    profile = (320,180) if tiny14(config.get("product_id")) else PROFILES[profile_id]
    state = {"job": job_name, "start": now(), "status": "QUEUED", "profile": profile_id, "controller_pid": os.getpid(),
             "quality_class": ("PRODUCTION_SHOWCASE" if config.get("template")=="unified" else "INTERNAL_SMOKE" if tiny14(config.get("product_id")) else "LEGACY_PREVIEW"),
             "previous_status": previous and previous["status"], "mode": "production-showcase" if config.get("template")=="unified" else "standard-candidate" if standard else "review",
             "stages": {}, "cache": {"rendered": [], "reused": []}}
    if life is not None:
        state.update(job_id=life.job,attempt_id=life.attempt,artifact_scope=life.scope)
    if facts is not None:
        state.update(job_id=facts.job, attempt_id=facts.attempt, artifact_scope=facts.scope)
    save(state_path, state)
    beginning = time.monotonic()
    try:
        state["status"] = "RUNNING"
        state["stages"]["validate"] = {"status": "RUNNING", "started": now(), "resources": []}
        save(state_path, state)
        try:
            if (fixture_evaluation or local_upload) and standard:
                raise Blocked("此任务仅生成带水印审核片。")
            inputs = validate(cad, config, fixture_evaluation=fixture_evaluation, local_upload=local_upload)
            if life is not None:
                for path,role,digest_ref in ((inputs["source_input"],"GLB" if inputs["source_input"].suffix==".glb" else "STEP",config["input_sha256"]), (inputs["blend"],"BLEND",config["blend_sha256"]), (inputs["manifest"],"SCENE_MANIFEST",config["scene_manifest_sha256"]), (inputs["glb"],"GLB",config["glb_sha256"]), (inputs["glb_qa"],"QA",config["glb_qa_sha256"])):
                    life.source(path,role,digest_ref)
            if standard:
                if profile_id == "720" or approval_path is None:
                    raise Blocked("正式候选须使用 1080p 或 4K，并提供书面审批记录。")
                state["approval"] = review_approval(approval_path, review_job, config, profile_id)
        except Exception as error:
            state["stages"]["validate"].update(status=classify(error), ended=now(), reason=str(error))
            raise
        state["stages"]["validate"].update(status="PASS", ended=now())
        tools = executable_hashes()
        if config["template"]=="unified":
            if digest(SCORE)!=SCORE_SHA:raise Blocked("正式配乐缺失或来源不一致")
            tools["approved_score_sha256"]=SCORE_SHA
        if standard:
            review_folder = WORK / "jobs" / review_job
            review_state = load(review_folder / "state.json")
            try:
                state["approved_frame_ledger_sha256"] = approved_frame_certificate(
                    review_folder, review_state, config["seconds"] * 30)
            except (OSError, TypeError, ValueError, KeyError) as error:
                raise Blocked(f"已审样片的独立帧证书无效: {error}") from error
        fingerprint = signature({**({"approved_score_sha256":SCORE_SHA} if config["template"]=="unified" else {}),"config": config, "scene": tools[SCENE.name],
                                 "blender": tools[BLENDER.name], "profile": profile_id, "frame_contract": "v2-png-known-volatile-text-v1",
                                 **({"approved_frames": state["approved_frame_ledger_sha256"]} if standard else {})})
        state.update(config=config, tools=tools, fingerprint=fingerprint)
        store = target / fingerprint
        if active is not None:
            check_stage_boundary("video", WORK, target)
            guard_local(WORK, target, cfg=disk_policy)
        store.mkdir(exist_ok=True)
        if life: life.begin(store/"configuration.json","VIDEO_CONFIG",(inputs["source_input"],inputs["glb"],inputs["glb_qa"]))
        save(store / "configuration.json", config)
        if life: life.end(store/"configuration.json")
        if fixture_evaluation:
            engineering_copy = store / "engineering.json"
            shutil.copyfile(inputs["engineering"], engineering_copy)
            field = "motion_config_sha256" if config["template"] == "operation" else "section_config_sha256"
            if digest(engineering_copy) != config[field]:
                raise Blocked("工程复验证据副本 SHA-256 失配。")
        renderer = store / "render_scene.py"
        if life: life.begin(renderer,"RENDER_SCRIPT")
        if not renderer.is_file() or digest(renderer) != tools[SCENE.name]:
            shutil.copyfile(SCENE, renderer)
        if digest(renderer) != tools[SCENE.name]:
            raise Blocked("渲染脚本在准备任务期间发生变化。")
        if life: life.end(renderer,tools[SCENE.name])
        scene_files = {}
        for key in ("blend", "manifest"):
            path = store / inputs[key].name
            expected = config["blend_sha256" if key == "blend" else "scene_manifest_sha256"]
            if life: life.begin(path,{"blend":"BLEND","manifest":"SCENE_MANIFEST"}[key],(inputs[key],))
            with life.use((inputs[key],),"copy-"+key) if life else nullcontext():
                if not path.is_file() or digest(path) != expected:
                    shutil.copyfile(inputs[key], path)
            if life: life.end(path,expected)
            if digest(path) != expected:
                raise Blocked("任务内 CAD 场景副本的 SHA-256 不一致。")
            scene_files[key] = path
        if previous and previous["status"] == "RUNNING":
            state["recovery"] = "上次任务未落盘终态，按缓存清单恢复。"
        if facts is not None:
            facts.store = store
            facts.register_cad_inputs([(cad / "receive/input.step", "STEP"), (scene_files["blend"], "BLEND"),
                                       (scene_files["manifest"], "QA"), (inputs["glb"], "GLB"),
                                       (inputs["glb_qa"], "QA"), (store / "configuration.json", "VIDEO_CONFIG"),
                                       (renderer, "RENDER_SCRIPT")])
            facts.snapshot("validate-closed")
        check_cancel = lambda: (target / "cancel").exists()

        def execute(name, command, folder, log, timeout=None, *, cpu_budget=8):
            if check_cancel():
                raise Cancelled("已取消生产任务。")
            elapsed = time.monotonic() - beginning
            if elapsed >= 21600:
                raise TimeoutError("任务已达累计执行上限。")
            row = {"status": "RUNNING", "started": now(), "resources": [], "log": str(log.relative_to(target))}
            state["stages"][name] = row
            save(state_path, state)
            stage = name.split("-")[0]
            ceiling = min(timeout or STAGE_LIMITS[stage], 21600 - elapsed)
            if life:
                life.stage(name)
                life.begin(log,"PROBE" if name=="media" else "LOG")
            try:
                run_video(command, folder, log, check_cancel, row["resources"],
                          work=WORK, target=target, timeout=ceiling, cpu_budget=cpu_budget)
            except Exception as error:
                row.update(status=classify(error), ended=now(), reason=str(error))
                raise
            if life: life.end(log)
            row.update(status="PASS", ended=now())
            save(state_path, state)

        count = config["seconds"] * 30
        frame_paths = []
        poses = []
        for start in range(1, count + 1, 30):
            indices = list(range(start, min(start + 30, count + 1)))
            chunk = store / f"frames-{start:06d}"
            chunk.mkdir(exist_ok=True)
            pose_path = chunk / f"poses-{start:06d}.json"
            if frames_ok(chunk, indices) and pose_path.is_file():
                state["cache"]["reused"].append(start)
            else:
                command = [BLENDER, "-b", "--factory-startup", "--disable-autoexec", "--offline-mode", "-t", str(video_cpu_policy()[0]),
                           scene_files["blend"], "--python-exit-code", "9", "--python", renderer, "--",
                           scene_files["manifest"], store / "configuration.json", chunk, *profile, *indices]
                render_deps=(scene_files["blend"],scene_files["manifest"],renderer,store/"configuration.json")
                if life:
                    for i in indices: life.begin(chunk/f"{i:06d}.png","FRAME",render_deps)
                    life.begin(pose_path,"FRAME_POSES",render_deps)
                with life.use(render_deps,"BLENDER") if life else nullcontext():
                    execute(f"render-{start:06d}", command, chunk, store / f"render-{start:06d}.log")
                for index in indices:
                    strip_new_png_volatile_metadata(chunk / f"{index:06d}.png")
                    with Image.open(chunk / f"{index:06d}.png") as frame:
                        assert frame.size == profile and frame.mode == "RGB"
                        frame.verify()
                hashes = {f"{n:06d}.png": digest(chunk / f"{n:06d}.png") for n in indices}
                hashes[pose_path.name] = digest(pose_path)
                if life:
                    for i in indices: life.end(chunk/f"{i:06d}.png",hashes[f"{i:06d}.png"])
                    life.end(pose_path,hashes[pose_path.name])
                    life.begin(chunk/"sha256.json","QA",(pose_path,))
                save(chunk / "sha256.json", hashes)
                if life: life.end(chunk/"sha256.json")
                state["cache"]["rendered"].append(start)
            chunk_paths = [chunk / f"{n:06d}.png" for n in indices]
            if facts is not None:
                chunk_hashes = load(chunk / "sha256.json")
                facts.sha_by_path.update({p.name:chunk_hashes[p.name] for p in chunk_paths})
                facts.after_chunk(chunk, chunk_paths, chunk_hashes, pose_path)
            frame_paths.extend(chunk_paths)
            poses.extend(load(pose_path))
        assert [row["frame"] for row in poses] == list(range(1, count + 1))
        if config["template"] in ("unified","exploded"):
            assert poses[-1]["restoration_error"] <= 1e-6
        parity_qa=None
        if config.get("viewer_layout") is not None:
            from showcase_parity import audit_poses
            parity_qa=audit_poses(config["showcase_plan"],poses,count)
        if life:
            life.begin(store/"poses.json","FRAME_POSES")
            life.begin(store/"frames.json","FRAME_LEDGER",frame_paths)
        save(store / "poses.json", poses)
        if life: life.end(store/"poses.json")
        save(store / "frames.json", {str(path.relative_to(store)): digest(path) for path in frame_paths})
        state["frame_sha256"] = digest(store / "frames.json")
        if life: life.end(store/"frames.json",state["frame_sha256"])
        if standard and state["frame_sha256"] != state["approved_frame_ledger_sha256"]:
            raise Blocked("正式候选帧与已审样片帧账本不一致。")

        media = store / "media"
        if active is not None:
            check_stage_boundary("video", WORK, target)
            guard_local(WORK, target, cfg=disk_policy)
        media.mkdir(exist_ok=True)
        overlay = media / "overlay.png"
        if life: life.begin(overlay,"ENCODE_OVERLAY",(store/"configuration.json",))
        make_overlay(overlay, profile, config, watermark=not standard,
                     compact=local_upload and job_name != config["product_id"])
        if life: life.end(overlay)
        overlay_input = ["-i", "overlay.png"]
        audio_args=["-an"]
        if config["template"]=="unified":
            seconds=config["seconds"]
            score=media/"score-v2.wav"
            if life: life.begin(score,"ENCODE_AUDIO",(store/"configuration.json",))
            shutil.copyfile(SCORE,score)
            if digest(score)!=SCORE_SHA:raise Blocked("配乐资产指纹与批准的 Astra v2 不符")
            if life:life.end(score,SCORE_SHA)
            overlay_input += ["-i",score.name]
            audio_args=["-map","[score]","-ac","2","-ar","48000","-c:a","aac","-b:a","192k"]
        
        overlay_filter = "[0:v][1:v]overlay=format=auto,format=yuv420p[v]"
        if config["template"]=="unified":
            atlas=media/"chapters.png"
            if life:life.begin(atlas,"ENCODE_OVERLAY",(store/"configuration.json",))
            chapter_rail(atlas,config["showcase_plan"]["explode"],config["showcase_plan"].get("expansion_kind")=="viewer_geometric")
            if life:life.end(atlas)
            overlay_input += ["-loop","1","-framerate","30","-i",atlas.name]
            cuts=[round(count*x) for x in ((.095,.25,.52,.67,.77,.91) if config["showcase_plan"]["explode"] else (.11,.28,.70,.89))]
            yi=str(72*len(cuts))
            for i in range(len(cuts)-1,-1,-1):yi=f"if(lt(n,{cuts[i]}),{72*i},{yi})"
            overlay_filter=("[0:v][1:v]overlay=format=auto[title];[3:v]format=rgba,crop=1080:72:0:'"+yi+"'"+"[rail];[title][rail]overlay=66:H-h-52:format=auto,format=yuv420p[v];"+score_filter(seconds))
        if config["template"] == "operation":
            make_overlay(media / "overlay-internal.png", profile, config, internal_view=True)
            overlay_input += ["-i", "overlay-internal.png"]
            overlay_filter = ("[0:v][1:v]overlay=enable='lt(n,225)'[outer];"
                              "[outer][2:v]overlay=enable='gte(n,225)',format=yuv420p[v]")
        encode_threads, preset, lookahead = (2, "veryfast", 8) if profile_id == "2160" else (6, "fast", 30)
        encode_threads = video_cpu_policy(budget=encode_threads)[0]
        # A fresh encoder namespace contains only this Attempt's frame aliases.
        sequence = Path(tempfile.mkdtemp(prefix="sequence-", dir=media))
        video = media / "review.part.mp4"
        encode_inputs=(*frame_paths,overlay,*((atlas,score) if config["template"]=="unified" else ()))
        if life: life.begin(video,"FFMPEG_TEMP",encode_inputs)
        with life.use(encode_inputs,"FFMPEG") if life else nullcontext():
            observer = None
            try:
                for path in frame_paths:
                    if path.parent.parent != store or path.resolve(strict=True) != path:
                        raise Blocked("encoder input is not an exact Attempt-owned frame")
                    os.link(path, sequence / path.name)
                if facts is not None:
                    observer = facts.start_encoding(video, sequence, frame_paths)
                execute("encode", [FFMPEG, "-nostdin", "-y", "-hide_banner", "-loglevel", "warning",
                              "-protocol_whitelist", "file", "-threads", "1", "-framerate", "30", "-start_number", "1",
                              "-i", f"{sequence.name}/%06d.png",
                              *overlay_input, "-filter_complex_threads", "2", "-filter_complex",
                              overlay_filter, "-map", "[v]",
                              "-fps_mode", "cfr", "-r", "30", "-frames:v", str(count), *audio_args,
                              "-threads", str(encode_threads), "-c:v", "libx264", "-preset", preset,
                              "-x264-params", f"rc-lookahead={lookahead}", "-crf", "16" if config["template"]=="unified" else "18",
                                  "-movflags", "+faststart", video.name], media, store / "encode.log", cpu_budget=encode_threads)
            finally:
                if observer is not None:
                    event, thread = observer
                    event.set()
                    thread.join()
                for link in sequence.iterdir():
                    try:
                        link.unlink()
                    except OSError as error:
                        state.setdefault("cleanup_errors", []).append(f"{link.name} · {error}")
                if facts is not None:
                    facts.after_encoding(video)
        if life: life.end(video)
        probe = store / f"ffprobe-{time.time_ns()}.json"
        with life.use((video,),"FFPROBE_AND_FULL_DECODE") if life else nullcontext():
            execute("media", [FFPROBE, "-v", "error", "-protocol_whitelist", "file", "-threads", "2", "-count_frames",
                              "-show_entries", "stream=index,codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,time_base,duration,nb_read_frames:frame=media_type,best_effort_timestamp,key_frame",
                              "-show_streams", "-show_frames", "-of", "json", video.name], media, probe, cpu_budget=2)
            execute("decode", [FFMPEG, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
                               "-threads", "2", "-i", video.name, "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-"], media, store / "decode.log", cpu_budget=2)
        if active is not None:
            check_stage_boundary("video", WORK, target)
            guard_local(WORK, target, cfg=disk_policy)
        qa = media_qa(video, probe, count, profile)
        if config["template"]=="unified" and qa.get("audio")!="AAC":raise Blocked("正式综合影片缺少预期音轨")
        qa.update(video_sha256=digest(video), frame_ledger_sha256=state["frame_sha256"], full_decode=True)
        if parity_qa:qa["viewer_parity"]=parity_qa
        if life: life.begin(store/"media-qa.json","QA",(video,probe,store/"decode.log",store/"frames.json"))
        save(store / "media-qa.json", qa)
        if life: life.end(store/"media-qa.json")
        final = store / ("全面展示.mp4" if config["template"]=="unified" else "正式候选.mp4" if standard else "审核用.mp4")
        for index in (1, count // 4, count // 2, count * 3 // 4, count):
            title_image = media / "overlay-internal.png" if config["template"] == "operation" and index >= 226 else overlay
            with Image.open(frame_paths[index - 1]).convert("RGBA") as raw, Image.open(title_image) as titles:
                Image.alpha_composite(raw, titles).convert("RGB").save(store / f"审核帧-{index:06d}.jpg", quality=91)
        # A crash after the atomic rename is recoverable without re-rendering.
        # A .part.mp4 is never a published candidate.
        # Final Python-side frames/contact sheets are written after the last external process.
        # Prove decoded bytes while still private, write lifecycle, then apply existing final cap.
        # Readers must still require the terminal receipt. Never install an over-cap or missing-proof final.
        retention_path = store / "video-lifecycle.json"
        proof = make_terminal_proof(target, store, config=config, tools=tools, media_qa=qa, final=video,
                                    ended=now(), approved_sha=state.get("approved_frame_ledger_sha256"))
        proof["media"] = final.name
        if life: life.begin(retention_path,"QA",(store/"media-qa.json",store/"frames.json"))
        save(retention_path, proof)
        if life: life.end(retention_path)
        if facts is not None:
            # Do not publish until the durable physical facts bind the full decode receipt.
            closed = facts.now()
            frame_fact = facts.note(store / "frames.json", "FRAME_LEDGER", qa="PASS", ended=closed, sha=True)
            facts.note(store / "media-qa.json", "QA", qa="PASS", ended=closed, sha=True)
            facts.note(retention_path, "QA", qa="PASS", ended=closed, sha=True)
            file_fact = facts.note(video, "FFMPEG_TEMP", qa="PASS", ended=closed, sha=True, dependencies=(frame_fact["artifact_id"],))
            if file_fact["sha256"] != qa["video_sha256"] or frame_fact["sha256"] != qa["frame_ledger_sha256"]:
                raise Blocked("physical artifact facts differ from terminal QA")
            verified = load(store / "frames.json")
            for frame in frame_paths:
                rel = frame.relative_to(WORK).as_posix()
                rec = facts.rows[rel]
                if rec["sha256"] != verified[str(frame.relative_to(store))] or rec["link_count"] != 1:
                    raise Blocked("Frame observation mismatches verified frame identity or writer closure")
                # The encoder aliases are absent; declared lineage is retained separately.
                rec.update(qa="PASS", phase="QA_PASSED", consumers=[])
            state["artifact_snapshot_sha256"] = facts.snapshot("decode-validated")
        upload_quota.check(force=True)
        state["task_disk_final"] = upload_quota.evidence()
        state.update(candidate=str(final.relative_to(target)), media_qa=qa,
                     # Legacy recovery can consume publish_pending, but candidate facts
                     # must bind the final path before allowing recovery to treat it as public.
                     approved_for_publication=False, publish_pending=False,
                     frame_lifecycle={"path":str(retention_path.relative_to(target)), "sha256":digest(retention_path)})
        if facts is None and life is None:
            state.update(publish_pending=True)
        save(state_path, state)
        if life: life.begin(final,"MP4",(video,store/"media-qa.json",store/"frames.json"))
        video.replace(final)
        if life:
            life.end(final,qa["video_sha256"])
            life.verify_publication(final,store/"media-qa.json",store/"frames.json",frame_paths,decode_ok=True,probe_ok=state["stages"]["media"]["status"]=="PASS",decode_stage=state["stages"]["decode"])
            from iva14_runtime import publication_ready
            publication_ready(life,final,state,active)
        if facts is not None:
            del facts.rows[video.relative_to(WORK).as_posix()]
            final_fact = facts.note(final, "MP4", qa="PASS", ended=facts.now(), sha=True, dependencies=(frame_fact["artifact_id"],))
            if final_fact["sha256"] != qa["video_sha256"]:
                raise Blocked("published file changed after verified rename")
            state["artifact_snapshot_sha256"] = facts.snapshot("deliverable-verified")
        shadow_evidence('NATIVE_DECODE_PUBLISHED',{'sha256':qa['video_sha256'],'media_probe':state['stages']['media']['status'],'decode':state['stages']['decode']['status'],'frames':count})
        state.update(status="PASS", publish_pending=False)
    except StagePressureHold as error:
        if life and not life.done: life.finish("DEFERRED",str(error),writers_exited=bool(active and active.writers_exited()))
        state.update(status="DEFERRED", reason=str(error), ended=now(),
                     seconds=round(time.monotonic() - beginning, 3))
        save(state_path, state)
        raise
    except Exception as error:
        state.update(status=classify(error), reason=f"{type(error).__name__}: {error}")
        if life and not life.done: life.finish(state["status"],state["reason"],writers_exited=bool(active and active.writers_exited()))
    state["ended"] = now()
    state["seconds"] = round(time.monotonic() - beginning, 3)
    save(state_path, state)
    return state


def classify(error):
    if isinstance(error, StagePressureHold):
        return "DEFERRED"
    if isinstance(error, WorkerGateRequired):
        return "BLOCKED"
    if isinstance(error, Cancelled):
        return "CANCELLED"
    if isinstance(error, Blocked):
        return "BLOCKED"
    return "FAIL"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cad", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("profile", choices=PROFILES)
    parser.add_argument("job")
    parser.add_argument("--approval", type=Path, help="绑定已审样片 SHA-256 的审批记录。")
    parser.add_argument("--review-job", help="已审样片任务 ID。")
    parser.add_argument("--fixture-evaluation", action="store_true", help="仅自建夹具几何复验，保留审核水印。")
    args = parser.parse_args()
    try:
        with render_lock():
            result = run_job(args.cad.resolve(), load(args.config), args.profile, args.job,
                             approval_path=args.approval, review_job=args.review_job,
                             fixture_evaluation=args.fixture_evaluation)
    except (OSError, WorkerGateRequired) as error:
        sys.exit(f"无法获取执行锁或读取输入。{error}")
    print(json.dumps({key: result.get(key) for key in ("job", "status", "candidate", "reason", "seconds")},
                     ensure_ascii=False))
    return int(result["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
