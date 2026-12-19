"""将阶段输入、执行入口与可复用签名连接起来。"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from config import BLENDER, HOME, NODE, PARSER, UPSTREAM, VIEWER, PHASE, Blocked, digest, inventory, load
from delivery import generate as deliver
from inputs import record_for
from viewer_stage import generate as generate_viewer, test as browser_test

DEPENDENCIES = {
    "receive": (), "audit": ("receive",), "geometry": ("receive", "audit"),
    "blender": ("geometry",), "export": ("geometry", "blender"), "qa": ("receive", "geometry", "export"),
    "viewer": ("export", "qa"), "browser": ("viewer",),
    "delivery": ("audit", "geometry", "blender", "export", "qa", "viewer", "browser"),
}


def local_hashes(directory, names):
    return {name: digest(directory / name) if (directory / name).is_file() else None for name in names}


def fingerprint(stage, state):
    base = {"config_version": state["settings"]["version"], "stage_contract": 1}
    base.update(local_hashes(HOME, ("stages.py",)))
    if stage == "receive":
        base.update(local_hashes(HOME, ("inputs.py",)))
        base.update(local_hashes(PARSER, ("input_manager.py",)))
        base.update(local_hashes(PHASE, ("CAD-Inputs/CAD-Input-Registry.json",)))
    if stage in ("audit", "geometry", "qa"):
        base.update(local_hashes(HOME, ("cad_worker.py", "isolated_cad.py", "limits.py")))
        base.update(local_hashes(UPSTREAM, ("common.py", "cad_reader.py", "mesher.py", "source_qa.py", "glb_validator.py")))
        base.update(local_hashes(PARSER, ("input_manager.py", "occt_reader.py")))
        base.update(local_hashes(PHASE, ("outputs/reports/Phase3-0-CAD-Audit.json", "qa/phase3-0-verification.json")))
        base["occt"] = state["toolchain"]["occt"]
        base["python"] = state["toolchain"]["python"]
    if stage == "geometry":
        base.update(local_hashes(UPSTREAM, ("display-names.json",)))
        base["tessellation"] = {key: state["settings"][key] for key in ("linear_mm", "angular_rad")}
    if stage in ("blender", "export"):
        base.update(local_hashes(HOME, ("blender_worker.py", "limits.py")))
        base.update(local_hashes(UPSTREAM, ("blender_scene.py", "common.py")))
        base["blender"] = state["toolchain"]["blender"]
    if stage == "viewer":
        base.update(local_hashes(HOME, ("viewer_stage.py",)))
        base["build"] = inventory(VIEWER / "dist")
    if stage == "browser":
        base.update(local_hashes(HOME, ("viewer_stage.py", "limits.py", "standalone.py")))
        base.update(local_hashes(VIEWER, ("browser.mjs", "package-lock.json")))
        base["channels"] = state["toolchain"]["browsers"]
        base["node"] = state["toolchain"]["node"]
    if stage == "delivery":
        base.update(local_hashes(HOME, ("delivery.py", "standalone.py")))
    return base


def toolchain(channels):
    from OCP import __version__
    versions = {}
    program = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    program32 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    for name, directory in (("chrome", program / "Google/Chrome/Application"), ("msedge", program32 / "Microsoft/Edge/Application")):
        if name in channels:
            versions[name] = sorted(p.name for p in directory.glob("*") if p.is_dir() and re.fullmatch(r"\d+(?:\.\d+){3}", p.name))
    blender = None
    if BLENDER.is_file():
        text = subprocess.check_output([str(BLENDER), "--version"], encoding="utf-8", errors="replace",
                                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=20).splitlines()
        blender = {"version": text[0], "path": str(BLENDER), "sha256": digest(BLENDER)}
    return {"python": sys.version.split()[0], "occt": __version__,
            "blender": blender, "node": subprocess.check_output([NODE, "--version"], text=True).strip() if NODE else None,
            "browsers": versions}


def execute(key, root, out, state, run):
    saved = root / "stages"
    if key == "receive":
        source = root / "input/input.step"
        if not source.is_file() or digest(source) != state["input"]["sha256"]:
            raise Blocked("任务输入文件缺失或 SHA-256 已变化，请提交原件。")
        from config import save
        shutil.copyfile(source, out / "input.step")
        save(out / "source.json", record_for(state["input"]))
    elif key in ("audit", "geometry", "qa"):
        run([sys.executable, "-I", "-B", HOME / "isolated_cad.py", key, saved, json.dumps(state["settings"], allow_nan=False)])
    elif key in ("blender", "export"):
        if not BLENDER.is_file():
            raise Blocked("找不到 Blender，请配置 PHASE33_BLENDER。")
        manifest = saved / "geometry/draft-manifest.json"
        command = [BLENDER, "-b", "--factory-startup", "--disable-autoexec", "-t", "4"]
        if key == "export":
            command.append(saved / "blender/model.blend")
        command.extend(["--python-exit-code", "9", "--python", HOME / "blender_worker.py", "--"])
        args = ["build", UPSTREAM, manifest, saved / "geometry/mesh-data.json", out / "model.blend"] if key == "blender" else [
            "export", UPSTREAM, manifest, out / "model.glb", out / "blender-reopen.json"]
        run(command + args)
        required = out / ("model.blend" if key == "blender" else "model.glb")
        if not required.is_file() or not required.stat().st_size:
            raise ValueError("Blender 阶段未写入有效输出。")
    elif key == "viewer":
        generate_viewer(saved, out, state["id"])
    elif key == "browser":
        browser_test(saved, out, run, list(state["toolchain"]["browsers"]))
    elif key == "delivery":
        deliver(saved, out, state)
