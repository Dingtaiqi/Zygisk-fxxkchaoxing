#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打包 cx-agent 为可刷入的 KernelSU/Magisk 模块 zip，并生成 update.json（模块更新接口）。

用法（在仓库根目录）：
  # 1) 先构建（生成 zygisk/src/cx_dex_core.h、out/arm64-v8a/*）
  MSYS_NO_PATHCONV=1 sh agent/build.sh
  # 2) 打包（默认版本取 agent/module.prop 的 version/versionCode）
  python agent/tools/pack_module.py
  # 3) 生成/更新 update.json（zipUrl/changelog 用给定 base URL 拼）
  python agent/tools/pack_module.py --update-json https://example.com/cxagent

产物：
  agent/out/cxagent-v1.0.0.zip        模块 zip（module.prop/service.sh/bin/zygisk/webroot/META-INF）
  agent/out/update.json               版本清单（size/sha256/zipUrl/changelog，供 module.prop 的 updateJson 指向）
  agent/update.json                   发布时复制到你的静态目录（可与 zip 同目录）

模块更新接口说明（KernelSU/Magisk 通用）：module.prop 里加一行
  updateJson=<update.json 的 https URL>
管理器的"模块更新"会拉取该 JSON，比较 versionCode 后下载 zipUrl 安装。
JSON 字段：version / versionCode / zipUrl / changelog（changelog 可为 URL 或文本）。
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # agent/
REPO = os.path.dirname(ROOT)
OUT = os.path.join(ROOT, "out")
BUILD = os.path.join(OUT, "arm64-v8a")
PROP = os.path.join(ROOT, "module.prop")

# Magisk 模块安装脚本（KernelSU 也接受该格式）
UPDATE_BINARY = r"""#!/sbin/sh

#################
# Initialization
#################

umask 022

# echo before loading util_functions
ui_print() { echo "$1"; }

require_new_magisk() {
  ui_print "*******************************"
  ui_print " Please install Magisk v20.4+! "
  ui_print "*******************************"
  exit 1
}

#########################
# Load util_functions.sh
#########################

OUTFD=$2
ZIPFILE=$3

mount /data 2>/dev/null

[ -f /data/adb/magisk/util_functions.sh ] || require_new_magisk
. /data/adb/magisk/util_functions.sh
[ $MAGISK_VER_CODE -lt 20400 ] && require_new_magisk

install_module

exit 0
"""
UPDATER_SCRIPT = "#MAGISK\n"


def read_prop():
    prop = {}
    with io.open(PROP, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            prop[k.strip()] = v.strip()
    return prop


def ensure_build():
    need = [
        os.path.join(BUILD, "libcxagentzygisk.so"),
        os.path.join(BUILD, "cxvolkeyd"),
        os.path.join(ROOT, "service.sh"),
        os.path.join(ROOT, "webroot", "index.html"),
    ]
    missing = [p for p in need if not os.path.isfile(p)]
    if missing:
        sys.stderr.write("缺少构建产物，请先运行 sh agent/build.sh：\n")
        for p in missing:
            sys.stderr.write("  - %s\n" % os.path.relpath(p, REPO))
        sys.exit(1)


def make_zip(prop, update_json_url=None, zip_name=None):
    version = prop.get("version", "v0.0.0")
    if not zip_name:
        zip_name = "cxagent-%s.zip" % version.replace("/", "_")
    zip_path = os.path.join(OUT, zip_name)

    prop_text = io.open(PROP, encoding="utf-8").read()
    if update_json_url:
        prop_text = re.sub(r"(?m)^updateJson=.*\n?", "", prop_text)
        prop_text = prop_text.rstrip("\n") + "\nupdateJson=%s\n" % update_json_url

    entries = []
    entries.append(("module.prop", prop_text.encode("utf-8")))
    entries.append(("META-INF/com/google/android/update-binary", UPDATE_BINARY.encode("utf-8")))
    entries.append(("META-INF/com/google/android/updater-script", UPDATER_SCRIPT.encode("utf-8")))
    entries.append(("service.sh", open(os.path.join(ROOT, "service.sh"), "rb").read()))
    entries.append(("bin/cxvolkeyd", open(os.path.join(BUILD, "cxvolkeyd"), "rb").read()))
    entries.append(("bin/cxtimegate", open(os.path.join(BUILD, "cxtimegate"), "rb").read()))
    entries.append(("zygisk/arm64-v8a.so", open(os.path.join(BUILD, "libcxagentzygisk.so"), "rb").read()))
    entries.append(("webroot/index.html", open(os.path.join(ROOT, "webroot", "index.html"), "rb").read()))

    os.makedirs(OUT, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for arcname, data in entries:
            zi = zipfile.ZipInfo(arcname)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (0o644 << 16)  # 普通文件；service.sh/so 由安装器统一 chmod
            z.writestr(zi, data)
        # 可执行位：update-binary / service.sh / cxvolkeyd
        info = z.getinfo("META-INF/com/google/android/update-binary")
        info.external_attr = (0o755 << 16)
        info = z.getinfo("service.sh")
        info.external_attr = (0o755 << 16)
        info = z.getinfo("bin/cxvolkeyd")
        info.external_attr = (0o755 << 16)
        info = z.getinfo("bin/cxtimegate")
        info.external_attr = (0o755 << 16)
    return zip_path, prop_text


def write_update_json(prop, zip_path, base_url, changelog=""):
    base = base_url.rstrip("/")
    zip_name = os.path.basename(zip_path)
    data = open(zip_path, "rb").read()
    doc = {
        "version": prop.get("version", "v0.0.0"),
        "versionCode": int(prop.get("versionCode", "1")),
        "zipUrl": "%s/%s" % (base, zip_name),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "changelog": changelog or "%s/CHANGELOG.md" % base,
    }
    out_update = os.path.join(OUT, "update.json")
    with io.open(out_update, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    # 发布副本（放仓库 agent/ 下，上传静态目录时连同 zip 一起上传）
    pub_update = os.path.join(ROOT, "update.json")
    with io.open(pub_update, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return out_update, pub_update, doc


GH_LATEST = "https://github.com/%s/releases/latest/download"


def read_changelog(version):
    """读 agent/CHANGELOG.md 里当前版本那一段，作为 update.json 的 changelog 文本。

    为什么要有这个（2026-10-29 用户反馈）：以前默认把 changelog 填成"发行页 URL"，
    管理器的「更新日志」点开只会跳浏览器，看不到改了什么。改成文本后更新弹窗直接显示。
    匹配规则：找 `## <version>` 开头的小节，取到下一个 `## ` 为止；找不到就返回空串。
    """
    path = os.path.join(ROOT, "CHANGELOG.md")
    try:
        text = io.open(path, encoding="utf-8").read()
    except OSError:
        return ""
    lines = text.splitlines()
    want = version.strip()
    out = []
    capturing = False
    for ln in lines:
        if ln.startswith("## "):
            if capturing:
                break
            if ln[3:].strip().startswith(want):
                capturing = True
            continue
        if capturing:
            out.append(ln)
    return "\n".join(out).strip()



def main():
    ap = argparse.ArgumentParser(description="打包 cx-agent 模块 zip / 生成 update.json")
    ap.add_argument("--update-json", metavar="BASE_URL",
                    help="同时生成 update.json，zipUrl/changelog 基于该 base URL 拼接，并把 updateJson 写进 zip 内 module.prop")
    ap.add_argument("--github-repo", metavar="OWNER/REPO",
                    help="GitHub 发布模式（可与 LSPosed 模块共用同一个 releases 页面）："
                         "生成 fixed-name 资产 cxagent.zip 与 update.json，"
                         "updateJson 指向 <repo>/releases/latest/download/update.json")
    ap.add_argument("--changelog", default="", help="changelog 字段内容（默认 <BASE_URL>/CHANGELOG.md）")
    ap.add_argument("--print-json", action="store_true", help="只打印即将生成的 update.json")
    args = ap.parse_args()

    ensure_build()
    prop = read_prop()
    if args.github_repo:
        gh = args.github_repo.strip().strip("/")
        if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", gh):
            sys.stderr.write("--github-repo 需要形如 Owner/Repo 的写法\n")
            sys.exit(1)
        base = GH_LATEST % gh
        update_json_url = base + "/update.json"
        zip_path, _prop_text = make_zip(prop, update_json_url, "cxagent.zip")
        # changelog 优先级：--changelog 显式参数 > agent/CHANGELOG.md 当前版本段 > 发行页 URL
        changelog = args.changelog or read_changelog(prop.get("version", ""))
        if not changelog:
            changelog = "https://github.com/%s/releases" % gh
            print("⚠️ 没找到 agent/CHANGELOG.md 里 %s 的段落，changelog 回退成发行页 URL"
                  % prop.get("version", ""))
        out_update, pub_update, doc = write_update_json(prop, zip_path, base, changelog)
        print("zip: %s (%d 字节)" % (os.path.relpath(zip_path, REPO), os.path.getsize(zip_path)))
        with zipfile.ZipFile(zip_path) as z:
            print("entries: %d" % len(z.namelist()))
        print("update.json: %s" % os.path.relpath(out_update, REPO))
        print("release copy: %s" % os.path.relpath(pub_update, REPO))
        if args.print_json:
            print(json.dumps(doc, ensure_ascii=False, indent=2))
        print("")
        print("GitHub Release 里需要上传的资产（同一个 release，和 LSPosed 模块的 apk 放一起）：")
        print("  - cxagent.zip     （Zygisk 模块包）")
        print("  - update.json     （KernelSU/Magisk 检查更新用）")
        print("  - <lsposed>.apk   （LSPosed 模块包，LSPosed 管理器从这里检查更新）")
        print("发布后模块的更新地址：%s" % update_json_url)
        return

    update_url = None
    if args.update_json:
        update_url = args.update_json.rstrip("/") + "/update.json"
    zip_path, _prop_text = make_zip(prop, update_url)
    print("zip: %s (%d 字节)" % (os.path.relpath(zip_path, REPO), os.path.getsize(zip_path)))

    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        print("entries: %d" % len(names))
        for n in names:
            print("  %s" % n)

    if args.update_json:
        out_update, pub_update, doc = write_update_json(prop, zip_path, args.update_json, args.changelog)
        if args.print_json:
            print(json.dumps(doc, ensure_ascii=False, indent=2))
        print("update.json: %s" % os.path.relpath(out_update, REPO))
        print("release copy: %s" % os.path.relpath(pub_update, REPO))


if __name__ == "__main__":
    main()
