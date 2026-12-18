"""Compile TeaVM's C output to WASI and validate newly generated project files."""
import os
import json
import hashlib
import re
from pathlib import Path
import subprocess
import sys
import tempfile

w = Path(os.environ.get("WASI_EXPERIMENT","C:/Java/guicedee-wasi-experiment"))
sys.path.insert(0, str(w/"scripts"))
from prepare_c import prepare

out = Path(os.environ.get("WASI_OUTPUT", "target/wasi")).resolve()
c = out/"c"
artifact = out/"project.wasm"
runtime = next((w/".tools").glob("wasmtime-*/wasmtime.exe"))
sdk = next((w/".tools").glob("wasi-sdk-*/bin/clang.exe")).parents[1]
if "--run-only" not in sys.argv:
    prepare(c, annotation_factory_headers=True, project_filesystem=True, restore_class_roots=True,
            retain_monitors=True, align_heap=True)
    # TeaVM tag ranges cover concrete implementations only. Array covariance
    # must also accept interface components (e.g. NgComponent[] as Annotation[]).
    pool = c/"wasi_arrayclass.c"
    source = pool.read_text()
    anchor = "int32_t teavm_isSupertypeOfArray("
    test = "return superclass->itemType->isSupertypeOf(superclass->itemType, subclass->itemType);"
    if source.count(anchor)!=1 or source.count(test)!=1:
        raise RuntimeError("TeaVM array runtime changed")
    source = source.replace(anchor, """
static int32_t wasi_extendsInterface(TeaVM_Class *base, TeaVM_Class *item) {
    if (base == item) return 1;
    for (int32_t i = 0; i < item->superinterfaceCount; ++i)
        if (wasi_extendsInterface(base, item->superinterfaces[i])) return 1;
    return 0;
}
""" + anchor).replace(test, """
    TeaVM_Class *base = superclass->itemType, *item = subclass->itemType;
    if (base == item) return 1;
    if ((item->modifiers & 0x0200) && wasi_extendsInterface(base, item)) return 1;
    return base->isSupertypeOf(base, item);
""")
    pool.write_text(source)
    subprocess.run([sdk/"bin/clang.exe", f"--sysroot={sdk/'share/wasi-sysroot'}", "-O0",
                    "-mllvm", "-wasm-enable-sjlj", "-mllvm", "-wasm-use-legacy-eh=false",
                    "-mexception-handling", "-Wno-incompatible-pointer-types", "-Wno-int-conversion",
                    "-Wno-parentheses-equality", "-Wno-unused-value", c/"wasi_all.c", "-lsetjmp", "-lm",
                    "-Wl,-z,stack-size=4194304", "-o", artifact], check=True)
project = Path(tempfile.mkdtemp(prefix="guest-",dir=out))
print(project, flush=True)
cmd = [runtime, "run", "-W", "exceptions=y", "-W", "timeout=60s"]
result = subprocess.run([*cmd,"--dir",str(project)+"::/project",artifact],
                        capture_output=True, timeout=120)
sys.stderr.buffer.write(result.stderr)
sys.stdout.buffer.write(result.stdout)
result.check_returncode()
log = result.stdout + result.stderr
if (b"SPI_COMPILE_APP_COMPLETE" not in result.stdout or b"WASI_LOG ERROR" in log
        or re.search(rb"(?m)^[\w.$]+(?:Exception|Error)(?::|\s*$)", log)):
    raise RuntimeError("Generator failed")
app = project/"webroot/darkfactory"
for name in ["package.json","angular.json","src/index.html","src/main.ts","src/app/app.config.ts",
             "src/app/za/co/gedmarc/web/MonitorBoot/MonitorBoot.ts",
             "src/app/com/jwebmp/core/base/angular/modules/services/angular/AngularRoutingModule/AngularRoutingModule.ts",
             "public/monitor-icons.js"]:
    if not (app/name).stat().st_size:
        raise RuntimeError("Empty output "+name)
routes = next(app.rglob("AngularRoutingModule.ts")).read_text(encoding="utf8")
if "ProbeRoute" not in routes or '"probe"' not in routes:
    raise RuntimeError("Missing registered route")
if "WASI project route" not in (app/"src/app/probe/ProbeRoute/ProbeRoute.html").read_text(encoding="utf8"):
    raise RuntimeError("Missing route template")
dynamic = next(app.rglob("DynamicData.ts")).read_text(encoding="utf8")
if not re.search(r"\bout\?\s*:\s*any\[\]", dynamic):
    raise RuntimeError("Missing reflected data field")


def compare(app):
    reference = Path(os.environ.get("WASI_REFERENCE", "target/jvm-features")) / "webroot" / app.name
    if reference.is_dir():
        expected = {f.relative_to(reference) for sub in ("src", "public") for f in (reference/sub).rglob("*") if f.is_file()}
        expected.update(Path(f) for f in [".npmrc", "angular.json", "package.json", "tsconfig.json", "tsconfig.app.json", "tsconfig.spec.json" if app.name == "darkfactory" else ".jwebmp-application-toolchain.json"])
        actual = {f.relative_to(app) for f in app.rglob("*") if f.is_file()}
        if expected != actual:
            raise RuntimeError(f"File set differs: {expected ^ actual}")
        changed = [f.as_posix() for f in sorted(expected) if (reference/f).read_bytes() != (app/f).read_bytes()]
        print(f"{app.name}: {len(expected)} files, byte differences: {changed}")
        for relative in changed:
            jvm = (reference/relative).read_text(encoding="utf8")
            guest = (app/relative).read_text(encoding="utf8")
            if relative == ".jwebmp-application-toolchain.json":
                # The JVM and WASI pretty printers use different line endings.
                # Compare the underlying manifests separately and check exact ownership in verify_features.
                if json.loads(jvm).keys() != json.loads(guest).keys():
                    raise RuntimeError("Ownership differs")
            elif relative in ("angular.json", "package.json"):
                if json.loads(jvm) != json.loads(guest):
                    raise RuntimeError("Configuration differs: " + relative)
            elif relative.endswith("TranslationService.ts"):
                # Reflection may enumerate methods in a different order. Compare whole bodies.
                def methods(source):
                    header, body = source.split("\n\t}\n", 1)
                    return header, sorted(part.strip() for part in body.split("\n}\n"))
                if methods(jvm) != methods(guest):
                    raise RuntimeError("Translation service differs")
            elif relative.endswith(("DynamicData.ts", "AngularRoutingModule.ts", "ProbeRecord.ts", ".json")):
                if jvm.strip() != guest.strip():
                    raise RuntimeError("Generated contract differs: " + relative)
            elif relative == "src/index.html":
                if sorted(jvm.splitlines()) != sorted(guest.splitlines()):
                    raise RuntimeError("Index contents differ")


def verify_features(app):
    def read(name):
        return (app / name).read_bytes().decode("utf8")

    bundles = "public/i18n/jwebmp/"
    for lang, label in (("en", "Ready"), ("fr", "Pr\u00eat")):
        if json.loads(read(bundles + lang + ".json")) != {"probe.status.label": label}:
            raise RuntimeError("Wrong dictionary for " + lang)
    if json.loads(read(bundles + "manifest.json")) != {
            "defaultLanguage": "en", "languages": ["en", "fr"], "namespaces": ["probe"]}:
        raise RuntimeError("Translation manifest mismatch")
    config = read("src/app/app.config.ts")
    if ("jwebmpInject(TranslationService).initialize()" not in config
            or "i18n/jwebmp/{language}.json" not in config
            or not next(app.rglob("TranslationService.ts")).stat().st_size):
        raise RuntimeError("Missing translation initialization")
    manifest = json.loads(read("package.json"))
    workspace = json.loads(read("angular.json"))
    dev = manifest["devDependencies"]
    if ("test" in workspace["projects"]["JWebMP"]["architect"] or "$schema" in workspace
            or (app / "tsconfig.spec.json").exists() or "@angular/cli" in dev
            or "@angular-devkit/architect" not in dev or "@jsverse/transloco" not in manifest["dependencies"]
            or manifest["scripts"]["build-prod"] != "architect JWebMP:build:production"):
        raise RuntimeError("Invalid applicationOnly toolchain")
    owned = json.loads(read(".jwebmp-application-toolchain.json"))
    if owned != {name: read(name) for name in ("package.json", "angular.json", "tsconfig.json", "tsconfig.app.json")}:
        raise RuntimeError("Incomplete ownership record")
    model = read("src/app/probe/ProbeRecord/ProbeRecord.ts")
    if "".join(model.split()) != "exportinterfaceProbeRecord{label?:string;count:number;enabled:boolean;tags?:string[];}":
        raise RuntimeError("Unexpected record model: " + model)


feature = project / "webroot/wasi-features"
verify_features(feature)
compare(app)
compare(feature)
if not (app / "tsconfig.spec.json").is_file() or (app / "public/i18n/jwebmp/manifest.json").exists():
    raise RuntimeError("Feature configuration leaked into the default monitor")
if (app/"public/monitor-icons.js").read_bytes()!=Path("src/main/resources/src/assets/monitor-icons.js").read_bytes():
    raise RuntimeError("Asset mismatch")
# Re-enter the same workspace, then check both preflight failure modes in a disposable guest.
def repeat(directory, refusal=None):
    run = subprocess.run([*cmd, "--dir", str(directory) + "::/project", artifact],
                         capture_output=True, timeout=120)
    output = run.stdout + run.stderr
    if refusal:
        # TeaVM prints Java frames but drops the message on an uncaught guest exception.
        frame = re.search(rb"(?m)^\s*at ([^(]+)\(", run.stderr)
        if (not run.returncode or not frame or not frame[1].endswith(b".AngularApplicationToolchain." + refusal)
                or b"SPI_COMPILE_APP_COMPLETE" in output):
            raise RuntimeError("Missing preflight refusal: " + output[-1200:].decode(errors="replace"))
    elif run.returncode or b"SPI_COMPILE_APP_COMPLETE" not in run.stdout or b"WASI_LOG ERROR" in output:
        raise RuntimeError("Regeneration failed: " + output[-1200:].decode(errors="replace"))


repeat(project)
verify_features(feature)
guard = Path(tempfile.mkdtemp(prefix="guard-", dir=out))
guard_app = guard / "webroot/wasi-features"
(guard_app / "src").mkdir(parents=True)
(guard_app / "src/custom.spec.ts").write_text("// user test")
repeat(guard, b"checkScaffold")
# AppUtils may touch an empty package.json while resolving the workspace.
package = guard_app / "package.json"
if (guard_app / "src/custom.spec.ts").read_text() != "// user test" or (package.exists() and package.stat().st_size):
    raise RuntimeError("Wrote configuration over existing tests")
edited = Path(tempfile.mkdtemp(prefix="edited-", dir=out))
repeat(edited)
custom = edited / "webroot/wasi-features/package.json"
custom.write_text('{"edited":true}')
repeat(edited, b"preflight")
if custom.read_text() != '{"edited":true}':
    raise RuntimeError("Overwrote user configuration")

denied=subprocess.run([*cmd,artifact],capture_output=True,timeout=120)
if denied.returncode == 0 or b"SPI_COMPILE_APP_COMPLETE" in denied.stdout:
    raise RuntimeError("Generation unexpectedly succeeded without a preopen")
print("WASI project verified", hashlib.sha256(artifact.read_bytes()).hexdigest(), "denied exit", denied.returncode, flush=True)
if "--host" in sys.argv:
    import shutil
    npm = shutil.which("npm.cmd")
    if not npm:
        raise RuntimeError("npm.cmd is required for --host")
    for workspace in (app, feature):
        for args in (["install", "--legacy-peer-deps", "--no-audit", "--no-fund"], ["run", "build-prod"]):
            subprocess.run([npm, *args], cwd=workspace, check=True, timeout=300, creationflags=subprocess.CREATE_NO_WINDOW)
        if not (workspace / "dist/jwebmp/browser/index.html").is_file():
            raise RuntimeError("No Angular browser build")
    for name in ("manifest.json", "en.json", "fr.json"):
        path = Path("i18n/jwebmp") / name
        if (feature / "public" / path).read_bytes() != (feature / "dist/jwebmp/browser" / path).read_bytes():
            raise RuntimeError("Missing production translation " + name)
    subprocess.run([feature / "node_modules/.bin/tsc.cmd", "--noEmit", "--skipLibCheck", "--ignoreConfig",
                    "src/app/probe/ProbeRecord/ProbeRecord.ts"], cwd=feature, check=True, timeout=60,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    print("Both production builds, translations and standalone model verified", flush=True)
