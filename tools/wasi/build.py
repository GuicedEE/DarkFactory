"""Run from DarkFactory after compiling the application and its framework dependencies."""
import os
from pathlib import Path
import subprocess
import sys

w = Path(os.environ.get("WASI_EXPERIMENT", "C:/Java/guicedee-wasi-experiment"))
suite = Path(os.environ.get("DEVSUITE", "C:/Java/DevSuite"))
cache = w / ".cache/m2"
out = Path(os.environ.get("WASI_OUTPUT", "target/wasi"))
classes = out / "probe-classes"
classes.mkdir(parents=True, exist_ok=True)
cp = [
    classes,
    w / "angular-render/target/classes",
    Path("target/classes"),
    suite / "GuicedEE/client/target/classes", suite / "JWebMP/core/target/classes",
    suite / "JWebMP/plugins/tsclient/target/classes",
    suite / "JWebMP/plugins/angular/target/classes",
]
for directory in cp:
    if not directory.is_dir():
        raise FileNotFoundError(directory)
for pattern in (
    "org/teavm/teavm-core/*-wasi-5/*.jar",
    "org/teavm/*/0.16.0/*.jar",
    "com/guicedee/experimental/*/*/*.jar",
    "tools/jackson/core/*/*-wasi-1/*.jar",
    "com/jcraft/jzlib/*/*.jar",
):
    matches = sorted(cache.glob(pattern))
    if not matches:
        raise FileNotFoundError(f"Missing WASI experiment inputs for {pattern}")
    cp.extend(matches)
# The experiment supplies a console logger. Avoid loading JVM logging backends.
for entry in Path("target/web-path.txt").read_text().strip().split(os.pathsep):
    if not any(s in Path(entry).name for s in ("log4j-core", "log4j-slf4j", "telemetry", "log4j-jul", "log4j-layout")):
        cp.append(Path(entry))
opts = out / "cp.args"
opts.write_text('-cp "' + os.pathsep.join(p.as_posix() for p in cp) + '"')
subprocess.run(["javac", "@"+str(opts), "-proc:none", "-d", classes, *Path("tools/wasi").glob("*.java")], check=True)
services = classes / "META-INF/services"
services.mkdir(parents=True, exist_ok=True)
(services / "com.guicedee.client.services.IGuiceDiscovery").write_text("probe.ProbeRoute$Registration\n")
(services / "com.jwebmp.core.base.angular.services.AngularResourceProvider").write_text("probe.ProbeRoute$Registration\n")
(services / "org.teavm.extension.spi.reflection.ReflectionPolicy").write_text("ProjectReflection\n")
(services / "org.teavm.vm.spi.TeaVMPlugin").write_text("ProjectPlatform\n")
(services / "org.teavm.classlib.ResourceSupplier").write_text("ProjectPlatform\n")
flags = ["-Dguicedee.wasi." + s + "=true" for s in ["typed", "render", "angular.components"]]
subprocess.run(["java", "-Xmx12g", "-Xss16m", *flags, "@"+str(opts), "Compile", out/"c"], check=True)
subprocess.run([sys.executable, "tools/wasi/execute.py"], check=True)
