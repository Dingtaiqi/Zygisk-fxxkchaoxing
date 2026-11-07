#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建 Zygisk 模块自己的 agent-core（stage 1/2/3a + Kotlin 作答 JS 编排层）：

  1) sync_core_sources.py    —— 把一代 app 的纯业务类源码抄到 agent/core/src（只改 package）
  2) gen_core_prompt.py      —— 从 native-lib.cpp 抽 12 题型 prompt，生成 SystemPrompt.java
  3) gen_answer_assets.py    —— 把作答 JS 资产（assets/answer/*.js + manifest.json）生成
                                AnswerAssets.kt（资产单一事实来源仍是仓库文件）
  4) gen_flow_assets.py      —— 把作答后流程 JS 资产（assets/flow/*.js + manifest.json）生成
                                AnswerFlowAssets.kt（同样以仓库文件为单一事实来源）
  5) kotlinc                 —— 编 agent/core/src/**/*.kt + 生成的 Answer*Assets.kt 到 out/classes
                                （老版 Kotlin 编译器，不引 Gradle；stdlib 随 dex 打包）
  6) javac                   —— 编剩下的 Java 到 out/classes（classpath 含 out/classes 里的 Kotlin 类）
  7) d8                      —— 转 out/dex/classes.dex（输入 = classes + jsoup.jar + kotlin-stdlib.jar）
  8) 打包                     —— out/agent-core.jar（内含 classes.dex，供 app_process / IMDCL 用）

为什么不引 Gradle：这个模块只产一个 dex，Gradle 太重；kotlinc 直接用
`kotlin-compiler-embeddable.jar` 跑 `K2JVMCompiler`（本机没有独立 kotlinc 也行，
Gradle 缓存里就有编译器）。
⚠️ **dex 里绝不能有 kotlin-reflect**（注入进程会闪退，见 AGENTS.md / README）：
    reflect/coroutines/annotations 只给"编译器的 java 进程"当 runtime，不进 out/classes、
    也不进 d8 输入。d8 的 Kotlin 输入只有 kotlin-stdlib.jar。

依赖：JDK(17 可用) + Android SDK 的 android.jar 与 d8（build-tools）+ Kotlin 工具链。
SDK 定位顺序：ANDROID_HOME / ANDROID_SDK_ROOT -> 仓库 local.properties 的 sdk.dir
              -> %LOCALAPPDATA%\\Android\\Sdk -> D:\\Android\\SDK -> C:\\Android\\Sdk
Kotlin 定位顺序（详见 find_kotlin_toolchain）：
              1) KOTLIN_HOME（指向 kotlinc 解压目录，含 lib/）
              2) KOTLIN_COMPILER_JAR / KOTLIN_STDLIB_JAR（直接指 jar）
              3) %USERPROFILE%\\.gradle\\caches 里的 org.jetbrains.kotlin 构件（Android 工程跑过就有）

用法：
  python agent/tools/build_core.py                # 构建（会先跑 sync，保持与一代同源）
  python agent/tools/build_core.py --no-sync      # 不重跑 sync（仅本地调试）
  python agent/tools/build_core.py --min-api 24   # 默认 24
  python agent/tools/build_core.py --emit-header  # 额外生成 agent/zygisk/src/cx_dex_core.h
"""
import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
CORE = ROOT / "agent/core"
OUT = CORE / "out"
SRC = CORE / "src"
GEN = OUT / "gen"
CLASSES = OUT / "classes"
DEX = OUT / "dex"
JAR = OUT / "agent-core.jar"
TOOLS = ROOT / "agent/tools"
HEADER = ROOT / "agent/zygisk/src/cx_dex_core.h"
# 第三方 jar：随仓库提交（保证复现），相对仓库路径定位，别写死绝对路径。
# jsoup 是读题 parser（QuestionParser）的唯一第三方依赖，1.17.2 = 一代用的版本；
# 许可证 MIT，见 agent/core/README.md。
LIBS = CORE / "libs"
JSOUP_JAR = LIBS / "jsoup-1.17.2.jar"
GEN_ASSETS_PY = TOOLS / "gen_answer_assets.py"
GEN_FLOW_ASSETS_PY = TOOLS / "gen_flow_assets.py"

# Kotlin 目标字节码 = Java 8（跟 javac 的 -source/-target 8 对齐，Android API 24 吃得下）
KOTLIN_JVM_TARGET = "1.8"
KT_COMPILER_MAIN = "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler"


def log(msg: str) -> None:
    print(f"[build_core] {msg}")


def die(msg: str) -> None:
    print(f"[build_core] ERROR: {msg}")
    sys.exit(1)


# ── SDK / 工具定位 ────────────────────────────────────────────────


def sdk_from_local_properties() -> pathlib.Path | None:
    p = ROOT / "local.properties"
    if not p.exists():
        return None
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("sdk.dir="):
            v = line.split("=", 1)[1]
            # Java properties 转义： D\:\\Android\\SDK -> D:\Android\SDK
            v = v.replace("\\:", ":").replace("\\\\", "\\")
            return pathlib.Path(v)
    return None


def find_sdk() -> pathlib.Path:
    cands = []
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(env):
            cands.append(pathlib.Path(os.environ[env]))
    lp = sdk_from_local_properties()
    if lp:
        cands.append(lp)
    if os.environ.get("LOCALAPPDATA"):
        cands.append(pathlib.Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk")
    cands += [pathlib.Path("D:/Android/SDK"), pathlib.Path("D:/Android/Sdk"), pathlib.Path("C:/Android/Sdk")]
    for c in cands:
        if c and (c / "platforms").is_dir() and (c / "build-tools").is_dir():
            return c
    die("找不到 Android SDK（设 ANDROID_HOME 或在 local.properties 写 sdk.dir）")
    raise AssertionError


def version_key(name: str):
    return [int(x) for x in re.findall(r"\d+", name)]


def find_android_jar(sdk: pathlib.Path, prefer_api: int = 36) -> pathlib.Path:
    plats = [p for p in (sdk / "platforms").iterdir() if (p / "android.jar").is_file()]
    if not plats:
        die(f"{sdk}/platforms 下没有 android.jar")
    exact = [p for p in plats if version_key(p.name)[:1] == [prefer_api]]
    pick = max(exact or plats, key=lambda p: version_key(p.name))
    return pick / "android.jar"


def find_d8(sdk: pathlib.Path) -> pathlib.Path | None:
    for d in sorted((sdk / "build-tools").iterdir(), key=lambda p: version_key(p.name), reverse=True):
        for name in ("d8.bat", "d8"):
            if (d / name).is_file():
                return d / name
    return None


# ── Kotlin 工具链定位 ─────────────────────────────────────────────
#
# 组成（Kotlin 2.x 的 `kotlin-compiler-embeddable.jar` 自己不带 stdlib/reflect）：
#   - compiler:   kotlin-compiler-embeddable-<ver>.jar（或 kotlinc 发行包的 kotlin-compiler.jar）
#   - stdlib:     kotlin-stdlib-<ver>.jar —— **唯一进 dex 的 Kotlin jar**
#   - 编译器运行期：kotlin-reflect + kotlinx-coroutines-core-jvm + org.jetbrains:annotations
#     （`java -cp ... K2JVMCompiler` 需要它们；**只给编译器进程，绝不进 dex**）
#
# 定位顺序：
#   1) KOTLIN_HOME（kotlinc 解压目录，lib/ 下有一整套 jar）——最推荐，版本自然一致；
#   2) KOTLIN_COMPILER_JAR / KOTLIN_STDLIB_JAR 直接指定，其余从 Gradle 缓存按版本补；
#   3) Gradle 缓存（%USERPROFILE%\.gradle\caches\modules-2\files-2.1）：
#      挑一个"compiler + stdlib + reflect 都齐"的最高版本。

KOTLIN_GROUP = "org.jetbrains.kotlin"
COROUTINES_GROUP = "org.jetbrains.kotlinx"
ANNOTATIONS_GROUP = "org.jetbrains"


class KotlinToolchain:
    def __init__(self, compiler: pathlib.Path, stdlib: pathlib.Path,
                 runtime_jars: list[pathlib.Path], source: str):
        self.compiler = compiler
        self.stdlib = stdlib
        self.runtime_jars = runtime_jars  # 给 `java -cp` 的编译器进程用（含 compiler/stdlib）
        self.source = source              # 解析来源（打印用）

    def compiler_classpath(self) -> str:
        return os.pathsep.join(str(p) for p in self.runtime_jars)

    def compiler_command(self) -> list[str]:
        return ["java", "-cp", self.compiler_classpath(), KT_COMPILER_MAIN]


def _env_path(name: str) -> pathlib.Path | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    p = pathlib.Path(raw).expanduser()
    if not p.is_file():
        die(f"{name}={raw} 不是文件（应指向 .jar）")
    return p


def _version_of(jar: pathlib.Path, artifact: str) -> str | None:
    """从 `<artifact>-<version>.jar` 的文件名里取版本；取不到（或 -sources/-javadoc）返回 None。"""
    prefix = artifact + "-"
    name = jar.name
    if not name.startswith(prefix) or not name.endswith(".jar"):
        return None
    if name.endswith("-sources.jar") or name.endswith("-javadoc.jar"):
        return None
    ver = name[len(prefix):-len(".jar")]
    return ver if re.fullmatch(r"\d+(?:\.\d+)+(?:[-.][A-Za-z0-9.]+)?", ver) else None


def _gradle_cache_root() -> pathlib.Path:
    if os.environ.get("GRADLE_USER_HOME"):
        base = pathlib.Path(os.environ["GRADLE_USER_HOME"])
    elif os.environ.get("USERPROFILE"):
        base = pathlib.Path(os.environ["USERPROFILE"]) / ".gradle"
    else:
        base = pathlib.Path.home() / ".gradle"
    return base / "caches/modules-2/files-2.1"


def _gradle_jars(group: str, artifact: str) -> list[pathlib.Path]:
    base = _gradle_cache_root() / group / artifact
    if not base.is_dir():
        return []
    found = []
    for version_dir in base.iterdir():
        if not version_dir.is_dir():
            continue
        for hash_dir in version_dir.iterdir():
            if not hash_dir.is_dir():
                continue
            for jar in hash_dir.glob("*.jar"):
                # 只收真正的二进制 jar（IDE 下过源码包时缓存里会有 -sources.jar）
                if jar.name.endswith(("-sources.jar", "-javadoc.jar")):
                    continue
                found.append(jar)
    return found


def _newest_jars(jars: list[pathlib.Path], artifact: str) -> list[pathlib.Path]:
    return sorted(jars, key=lambda p: version_key(_version_of(p, artifact) or "0"), reverse=True)


def _pick_version(versions: dict[str, dict[str, list[pathlib.Path]]], artifact: str,
                  want: str | None) -> pathlib.Path | None:
    if want and versions.get(want, {}).get(artifact):
        return versions[want][artifact][0]
    for ver in sorted(versions, key=version_key, reverse=True):
        if versions[ver].get(artifact):
            return versions[ver][artifact][0]
    return None


def _gradle_kotlin_versions() -> dict[str, dict[str, list[pathlib.Path]]]:
    """{版本: {"kotlin-compiler-embeddable": [...], "kotlin-stdlib": [...], "kotlin-reflect": [...]}}"""
    out: dict[str, dict[str, list[pathlib.Path]]] = {}
    for artifact in ("kotlin-compiler-embeddable", "kotlin-stdlib", "kotlin-reflect"):
        for jar in _gradle_jars(KOTLIN_GROUP, artifact):
            ver = _version_of(jar, artifact)
            if ver:
                out.setdefault(ver, {}).setdefault(artifact, []).append(jar)
    for per in out.values():
        for artifact, jars in per.items():
            per[artifact] = _newest_jars(jars, artifact)
    return out


def _kotlin_home_lib() -> pathlib.Path | None:
    raw = os.environ.get("KOTLIN_HOME", "").strip()
    if not raw:
        return None
    home = pathlib.Path(raw).expanduser()
    lib = home / "lib" if (home / "lib").is_dir() else home
    if not lib.is_dir():
        die(f"KOTLIN_HOME={raw} 下没有 lib/ 目录（应指向 kotlinc 解压目录）")
    return lib


def _runtime_from_home(lib: pathlib.Path, compiler: pathlib.Path,
                       stdlib: pathlib.Path) -> list[pathlib.Path]:
    """kotlinc 发行包：lib/ 下所有 jar 一起上编译器的 classpath（含 reflect/coroutines/...）。"""
    others = [p for p in sorted(lib.glob("*.jar"))
              if p not in (compiler, stdlib) and "kotlin-compiler" not in p.name]
    return [compiler, stdlib] + others


INSTALL_HINT = (
    "找不到 Kotlin 工具链。任选一种办法：\n"
    "  1) 设 KOTLIN_HOME 指向 kotlinc 解压目录（lib/ 下有 kotlin-compiler.jar、kotlin-stdlib.jar…）；\n"
    "  2) 设 KOTLIN_COMPILER_JAR / KOTLIN_STDLIB_JAR 直接指 jar，其余依赖从 Gradle 缓存补；\n"
    "  3) 让 Gradle 缓存里有 org.jetbrains.kotlin:kotlin-compiler-embeddable 及同版本\n"
    "     kotlin-stdlib / kotlin-reflect（Android 工程跑过一次 Gradle 构建通常就有）；\n"
    "     Linux/macOS 上也可以 `sdk install kotlin` 或用 JetBrains 发行包。"
)


def find_kotlin_toolchain() -> KotlinToolchain:
    home_lib = _kotlin_home_lib()
    compiler = _env_path("KOTLIN_COMPILER_JAR")
    stdlib = _env_path("KOTLIN_STDLIB_JAR")

    # ① KOTLIN_HOME：编译器/标准库/编译期依赖全从 lib/ 拿（版本天然一致）。
    if home_lib is not None:
        if compiler is None:
            compiler = _first_file(home_lib, "kotlin-compiler-embeddable-*.jar") or \
                       _first_file(home_lib, "kotlin-compiler*.jar")
        if stdlib is None:
            stdlib = _first_file(home_lib, "kotlin-stdlib-*.jar",
                                 exclude=("jdk7", "jdk8", "jdk9", "jdk10")) or \
                     _first_file(home_lib, "kotlin-stdlib.jar")
        if compiler and stdlib:
            return KotlinToolchain(compiler, stdlib,
                                   _runtime_from_home(home_lib, compiler, stdlib),
                                   source=f"KOTLIN_HOME={home_lib}")

    # ② 显式 jar + Gradle 缓存补编译期依赖。
    versions = _gradle_kotlin_versions()
    if compiler is None:
        best = None
        for ver in sorted(versions, key=version_key, reverse=True):
            have = versions[ver]
            if have.get("kotlin-compiler-embeddable") and have.get("kotlin-stdlib") \
                    and have.get("kotlin-reflect"):
                best = ver
                break
        if best is None:
            missing = [p for p in (compiler, stdlib) if p is None]
            die(INSTALL_HINT + (f"\n  （当前缺: {missing}；Gradle 缓存 "
                                f"{_gradle_cache_root()} 里没有可用的 Kotlin 构件）" if missing else ""))
        compiler = versions[best]["kotlin-compiler-embeddable"][0]
    compiler_ver = _version_of(compiler, "kotlin-compiler-embeddable") \
        or _version_of(compiler, "kotlin-compiler")

    if stdlib is None:
        stdlib = _pick_version(versions, "kotlin-stdlib", compiler_ver)
        if stdlib is None:
            die(INSTALL_HINT + "\n  （缺 kotlin-stdlib.jar，进 dex 必须有它）")
    reflect = _pick_version(versions, "kotlin-reflect", compiler_ver)
    if reflect is None:
        die(INSTALL_HINT + "\n  （缺 kotlin-reflect.jar，编译器的 java 进程需要它，**不进 dex**）")

    coroutines = _newest_jars(_gradle_jars(COROUTINES_GROUP, "kotlinx-coroutines-core-jvm"),
                              "kotlinx-coroutines-core-jvm")
    if not coroutines:
        die(INSTALL_HINT + "\n  （缺 kotlinx-coroutines-core-jvm.jar，编译器的 java 进程需要它）")
    ann = _newest_jars(_gradle_jars(ANNOTATIONS_GROUP, "annotations"), "annotations")
    if not ann:
        die(INSTALL_HINT + "\n  （缺 org.jetbrains:annotations，编译器的 java 进程需要它）")
    # 编译器 2.x 依赖 annotations 13.0（新版本通常兼容，优先用 13.0 保证一致）
    ann13 = [p for p in ann if "13.0" in p.name]
    annotations = (ann13 or ann)[0]

    return KotlinToolchain(compiler, stdlib, [compiler, stdlib, reflect, coroutines[0], annotations],
                           source="KOTLIN_HOME/KOTLIN_* + Gradle 缓存" if home_lib else "Gradle 缓存")


def _first_file(directory: pathlib.Path, pattern: str, exclude=()) -> pathlib.Path | None:
    hits = [p for p in directory.glob(pattern)
            if p.is_file() and not any(x in p.name for x in exclude)]
    if not hits:
        return None
    return sorted(hits, key=lambda p: version_key(p.name), reverse=True)[0]


def kotlin_compiler_version(tc: KotlinToolchain) -> str:
    """跑一次 `K2JVMCompiler -version`，返回 "kotlinc-jvm 2.2.20 (JRE 17...)"（拿不到返回 unknown）。"""
    cmd = tc.compiler_command() + ["-version"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    text = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    for line in text.splitlines():
        if "kotlinc" in line:
            return line.strip()
    if r.returncode != 0:
        die(f"Kotlin 编译器跑不起来（exit {r.returncode}）:\n{text[:2000]}")
    return "unknown"


def log_toolchain(tc: KotlinToolchain) -> None:
    log(f"kotlin 编译器: {tc.compiler}")
    log(f"kotlin 版本: {kotlin_compiler_version(tc)}")
    log(f"kotlin stdlib: {tc.stdlib}（会随 dex 打进 classes.dex）")
    log("kotlin 编译期 runtime（只给编译器的 java 进程，**不进 dex**）: "
        + ", ".join(p.name for p in tc.runtime_jars[2:]))
    log(f"工具链来源: {tc.source}")


# ── 构建步骤 ──────────────────────────────────────────────────────


def run(cmd, cwd=None) -> None:
    log("run: " + " ".join(str(c) for c in cmd))
    r = subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None)
    if r.returncode != 0:
        die(f"命令失败（exit {r.returncode}）: {cmd[0]}")


def step_sync() -> None:
    run([sys.executable, TOOLS / "sync_core_sources.py"])


def step_prompt() -> None:
    run([sys.executable, TOOLS / "gen_core_prompt.py"])


def step_answer_assets() -> None:
    run([sys.executable, GEN_ASSETS_PY])


def step_flow_assets() -> None:
    run([sys.executable, GEN_FLOW_ASSETS_PY])


def step_kotlinc(tc: KotlinToolchain, android_jar: pathlib.Path) -> None:
    kotlin_sources = sorted(str(p) for p in list(SRC.rglob("*.kt")) + list(GEN.rglob("*.kt")))
    if not kotlin_sources:
        die("没有 Kotlin 源（agent/core/src/**/*.kt 为空？AnswerScripts.kt 丢了？）")
    CLASSES.mkdir(parents=True, exist_ok=True)
    # 编译目标 classpath = 平台 android.jar + jsoup + kotlin-stdlib
    classpath = os.pathsep.join([str(android_jar), str(JSOUP_JAR), str(tc.stdlib)])
    # -Xjava-source-roots：让 Kotlin 也能按源码看见同工程的 Java 类。
    # javac 排在 kotlinc 之后（Java 调用 Kotlin 靠 out/classes），所以 Kotlin 反过来引用
    # Java 类时必须靠这个参数，否则"先 kotlinc 后 javac"的顺序编不过（给后续编排层留路）。
    # 注意：该选项是"一次一个目录"，多个目录要重复传（拼成一个带 ; 的串会被当成单个路径）。
    java_roots = [str(SRC), str(GEN)]
    cmd = tc.compiler_command() + [
        "-no-stdlib",  # 标准库由 -classpath 显式给（构建不依赖 KOTLIN_HOME 目录布局）
        "-jvm-target", KOTLIN_JVM_TARGET,
    ] + ["-Xjava-source-roots=" + root for root in java_roots] + [
        "-classpath", classpath,
        "-d", str(CLASSES),
    ] + kotlin_sources
    log(f"kotlinc: {len(kotlin_sources)} 个 .kt -> {CLASSES.relative_to(ROOT)}")
    run(cmd)


def step_javac(android_jar: pathlib.Path, min_api: int, tc: KotlinToolchain) -> None:
    sources = sorted(str(p) for p in list(SRC.rglob("*.java")) + list(GEN.rglob("*.java")))
    if not sources:
        die("没有 Java 源（agent/core/src 为空？）")
    if not JSOUP_JAR.is_file():
        die(f"缺少 jsoup jar：{JSOUP_JAR.relative_to(ROOT)}（读题 parser 需要它，见 README）")
    CLASSES.mkdir(parents=True, exist_ok=True)
    src_list = OUT / "sources.txt"
    src_list.write_text("\n".join(sources) + "\n", encoding="utf-8")
    # classpath = android.jar + jsoup + kotlin-stdlib + out/classes（里面已有 kotlinc 编出的类，
    # 例如 AgentBridge 转调 AnswerScripts）；os.pathsep 在 Windows 是 ';'
    classpath = os.pathsep.join([str(android_jar), str(JSOUP_JAR), str(tc.stdlib), str(CLASSES)])
    run([
        "javac",
        "-source", "8", "-target", "8",
        "-encoding", "UTF-8",
        "-nowarn",
        "-classpath", classpath,
        "-d", str(CLASSES),
        "@" + str(src_list),
    ])


def step_d8(android_jar: pathlib.Path, min_api: int, tc: KotlinToolchain) -> None:
    d8 = find_d8(find_sdk())
    if d8 is None:
        die("找不到 d8（Android SDK build-tools）")
    classes = sorted(str(p) for p in CLASSES.rglob("*.class"))
    if not classes:
        die("javac/kotlinc 没产出 class")
    if not JSOUP_JAR.is_file():
        die(f"缺少 jsoup jar：{JSOUP_JAR.relative_to(ROOT)}（否则 dex 里没有 org.jsoup）")
    DEX.mkdir(parents=True, exist_ok=True)
    # d8 输入 = 我们自己的 class + jsoup jar + kotlin-stdlib jar（stdlib 必须一起进 classes.dex，
    # 注入进程里没有第二个 classloader 帮它找 stdlib；kotlin-reflect 绝不在这里）。
    inputs = [str(JSOUP_JAR), str(tc.stdlib)]
    log(f"d8 输入: {len(classes)} 个 .class + {', '.join(p.name for p in (JSOUP_JAR, tc.stdlib))}")
    args = [
        str(d8),
        "--min-api", str(min_api),
        "--lib", str(android_jar),
        "--output", str(DEX),
    ] + classes + inputs
    if d8.suffix.lower() == ".bat":
        run(["cmd", "/c"] + args)
    else:
        run(args)
    dex = DEX / "classes.dex"
    if not dex.is_file():
        die("d8 没产出 classes.dex")


def step_jar() -> None:
    dex = DEX / "classes.dex"
    with zipfile.ZipFile(JAR, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(dex, "classes.dex")
    size = JAR.stat().st_size
    sha = hashlib.sha256(JAR.read_bytes()).hexdigest()
    log(f"jar: {JAR.relative_to(ROOT)}  {size} bytes  sha256={sha}")
    log(f"dex: {(dex.stat().st_size)} bytes")


def step_header() -> None:
    """把 classes.dex 转成 C 头（zygisk 壳用 IMDCL 装载它）。

    生成物不入库（.gitignore 忽略）；build.sh 会在编壳之前调本脚本 --emit-header。
    """
    dex = (DEX / "classes.dex").read_bytes()
    sha = hashlib.sha256(dex).hexdigest()
    lines = [
        "// ⚠️ 生成物，勿手改：由 agent/tools/build_core.py 从 agent/core/out/dex/classes.dex 生成。",
        "//    内容 = 从 app(LSPosed 模块)抄进 agent/core 的业务层（两模块独立，仅源码级复用）。",
        f"//    dex sha256={sha}",
        f"static const unsigned int CX_CORE_DEX_LEN = {len(dex)};",
        "static const unsigned char CX_CORE_DEX[] = {",
    ]
    for i in range(0, len(dex), 16):
        chunk = ",".join(f"0x{b:02x}" for b in dex[i:i + 16])
        lines.append("  " + chunk + ",")
    lines.append("};")
    lines.append("")
    HEADER.write_text("\n".join(lines), encoding="utf-8")
    log(f"header: {HEADER.relative_to(ROOT)}  {HEADER.stat().st_size} bytes  dex sha256={sha}")


def _size_of(path: pathlib.Path) -> int | None:
    return path.stat().st_size if path.is_file() else None


def log_size_change(label: str, old: int | None, new: int) -> None:
    if old is None:
        log(f"{label}: {new} bytes（上次没有产物，无法比较）")
        return
    delta = new - old
    ratio = (new / old) if old else 0.0
    log(f"{label}: {old} -> {new} bytes ({delta:+d}, x{ratio:.2f})")


def main() -> int:
    argv = sys.argv[1:]
    do_sync = "--no-sync" not in argv
    min_api = 24
    if "--min-api" in argv:
        min_api = int(argv[argv.index("--min-api") + 1])

    sdk = find_sdk()
    android_jar = find_android_jar(sdk)
    log(f"SDK={sdk}")
    log(f"android.jar={android_jar}")

    # Kotlin 工具链先定位/自检（找不到就早点报，别等 sync 完才失败）
    tc = find_kotlin_toolchain()
    log_toolchain(tc)

    # 删 out 之前先记下上一轮的产物大小，收尾打印"Kotlin 接入前后"的 dex/jar 变化。
    old_dex = _size_of(DEX / "classes.dex")
    old_jar = _size_of(JAR)

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True, exist_ok=True)
    GEN.mkdir(parents=True, exist_ok=True)

    if do_sync:
        step_sync()
    else:
        log("跳过 sync（--no-sync）")
    step_prompt()
    step_answer_assets()
    step_flow_assets()
    step_kotlinc(tc, android_jar)
    step_javac(android_jar, min_api, tc)
    step_d8(android_jar, min_api, tc)
    step_jar()
    log_size_change("dex 大小变化", old_dex, (DEX / "classes.dex").stat().st_size)
    log_size_change("jar 大小变化", old_jar, JAR.stat().st_size)
    if "--emit-header" in argv:
        step_header()
    log("完成。下一步（设备冒烟，见 agent/core/README.md）：")
    log("  adb push agent/core/out/agent-core.jar /data/local/tmp/cx-agent-core/agent-core.jar")
    return 0


if __name__ == "__main__":
    sys.exit(main())
