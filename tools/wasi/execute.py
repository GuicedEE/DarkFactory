"""Compile TeaVM's C output to WASI and validate newly generated project files."""
import os
import hashlib
import re
from pathlib import Path
import subprocess
import sys
import tempfile

from verify_project import verify, verify_features, build_browser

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
feature = verify(project, Path(os.environ.get("WASI_REFERENCE", "target/jvm-features")))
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
    build_browser(project)
