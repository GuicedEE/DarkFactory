"""Exercise the real JVM and GraalVM factory entry points in monitor mode only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wasi"))
from verify_project import build_browser, verify, verify_features

out = Path("target/native-probe").resolve()
image = out / "factory-probe.exe"
args = (out / "probe.args").read_text().splitlines()
classpath = args[args.index("-cp") + 1].strip('"')
work = Path(tempfile.mkdtemp(prefix="run-", dir=out))
print(work, flush=True)
config = json.loads(Path("factory.example.json").read_text(encoding="utf-8-sig"))
if not config["orchestrators"] or any(team.get("mode") != "MONITOR" for team in config["orchestrators"]):
    raise RuntimeError("Qualification requires MONITOR for every orchestrator")
# Pin the checked monitor settings for the duration of the test.
settings = work / "monitor.json"
settings.write_text(json.dumps(config), encoding="utf8")
env = dict(os.environ, JWEBMP_PROCESS_ANGULAR_TS="true")
jvm = work / "jvm"
native = work / "native"


def run(name, project, refusal=None):
    output = "-Djwebmp.outputDirectory=" + str(project)
    if project == jvm:
        launcher = [Path(env["GRAALVM_HOME"]) / "bin/java.exe", output, "-cp", classpath, "za.co.gedmarc.Main"]
    else:
        launcher = [image, output]
    log = work / (name + ".log")
    with log.open("wb") as stream:
        result = subprocess.run([*launcher, settings, "--once"], stdout=stream, stderr=subprocess.STDOUT,
                                env=env, creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
    text = log.read_text(encoding="utf8", errors="replace")
    for line in text.splitlines():
        if "Generating @NgApp" in line or "Pre-destroy services execution completed" in line:
            print(line, flush=True)
    if result.returncode or "Pre-destroy services execution completed" not in text or "Failed: 0" not in text:
        raise RuntimeError(f"{name} startup or shutdown failed, see {log}")
    if refusal:
        if refusal not in text:
            raise RuntimeError(f"Missing preflight failure in {log}")
    elif ("ERROR" in text or "Exception:" in text or "Generating @NgApp (FeatureApp)" not in text
          or "Generating @NgApp (MonitorApplication)" not in text):
        raise RuntimeError(f"Generator failed, see {log}")


print("Native SHA256", hashlib.sha256(image.read_bytes()).hexdigest(), flush=True)
run("reference", jvm)
run("generate", native)
verify_features(jvm / "webroot/wasi-features")
verify(native, jvm)
run("regenerate", native)
verify(native, jvm)
guard = work / "guard"
feature = guard / "webroot/wasi-features"
test = feature / "src/custom.spec.ts"
test.parent.mkdir(parents=True)
test.write_text("// user test")
run("existing-test", guard, "Existing test/lint configuration")
if test.read_text() != "// user test":
    raise RuntimeError("Modified existing tests")
edited = work / "edited"
run("owned", edited)
manifest = edited / "webroot/wasi-features/package.json"
manifest.write_text('{"edited":true}')
run("edited", edited, "Preserve and review existing configuration")
if manifest.read_text() != '{"edited":true}':
    raise RuntimeError("Modified user manifest")
print("Native SPI generation, regeneration and preflight verified", flush=True)
if "--host" in sys.argv:
    build_browser(native)
