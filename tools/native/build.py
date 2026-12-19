"""Use the application's Maven native profile with the extra test-only SPI providers."""
import os
from pathlib import Path
import subprocess
import sys

graal = Path(os.environ["GRAALVM_HOME"]) / "bin"
out = Path("target/native-probe").resolve()
classes = out / "classes"
services = classes / "META-INF/services"
services.mkdir(parents=True, exist_ok=True)
profile = max(Path("target/tmp").glob("native-image-*.args"), key=lambda f: f.stat().st_mtime)
args = profile.read_text().splitlines()
cp = args.index("-cp") + 1
paths = [Path(p.replace("\\\\", "\\")) for p in args[cp].split(os.pathsep)]
if paths[0].resolve() != Path("target/classes").resolve():
    raise RuntimeError("Expected the DarkFactory native:compile-no-fork argument file")
suite = Path(os.environ.get("DEVSUITE", "C:/Java/DevSuite"))
modules = {"typescript-client": "tsclient", "angular": "angular"}
for i, path in enumerate(paths):
    if "--local-framework" in sys.argv and path.parent.parent.name in modules:
        paths[i] = suite / "JWebMP/plugins" / modules[path.parent.parent.name] / "target" / path.name
    if not paths[i].exists():
        raise FileNotFoundError(paths[i])
classpath = os.pathsep.join(p.as_posix() for p in [classes, *paths])
args[cp] = '"' + classpath + '"'
args[args.index("-o")+1] = '"' + (out / "factory-probe").as_posix() + '"'
opts = out / "probe.args"
opts.write_text("\n".join(args) + "\n")
sources = [Path("tools/wasi") / (name + ".java") for name in ("ProbeRoute", "FeatureApp", "ProbeRecord")]
subprocess.run([graal/"javac.exe", "-proc:none", "-cp", classpath, "-d", classes,
                *sources, "tools/native/ProbeNativeConfig.java"], check=True)
for spi in ("com.guicedee.client.services.IGuiceDiscovery",
            "com.jwebmp.core.base.angular.services.AngularResourceProvider"):
    (services / spi).write_text("probe.ProbeRoute$Registration\n")
(services / "com.guicedee.nativeimage.GuiceNativeConfiguration").write_text("probe.ProbeNativeConfig\n")
result = subprocess.run([graal/"native-image.cmd", "@"+str(opts), "za.co.gedmarc.Main"],
               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
sys.stdout.buffer.write(result.stdout)
result.check_returncode()
